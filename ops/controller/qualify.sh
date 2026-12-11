#!/usr/bin/env bash
# Trusted controller only. Candidate code never receives credentials or writable oracle files.
set -euo pipefail
umask 077
[[ $# == 2 && $1 =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && $2 =~ ^[0-9a-f]{40}$ ]] || { echo 'usage: qualify.sh OWNER/REPO SHA' >&2; exit 2; }
target=$1 sha=$2
[[ $target == "${GFLO_SELF_REPO:-gradrix/gflo}" ]] || { echo 'qualification only supports configured self repository' >&2; exit 2; }
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}")
[[ -n $TOKEN ]]
suite=${GFLO_QUALIFICATION_SUITE:-$HOME/.local/share/gflo/qualification}
state=${GFLO_QUALIFICATION_STATE:-$HOME/.local/state/gflo/qualification}
mkdir -p "$state"; chmod 700 "$state"
work=$(mktemp -d "$state/run.XXXXXX")
container=gflo-qualification-$(basename "$work" | tr '[:upper:].' '[:lower:]-')-$$
posted=0
status() {
  local payload
  payload=$(jq -nc --arg state "$1" --arg description "$2" '{state:$state,context:"trusted/outcomes",description:$description}')
  curl -fsS --connect-timeout 10 --max-time 30 -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' \
    -X POST "$API/repos/$target/statuses/$sha" -d "$payload" >/dev/null
}
cleanup() {
  code=$?
  trap - EXIT INT TERM
  docker rm -f "$container" >/dev/null 2>&1 || true
  rm -rf "$work"
  if [[ $code != 0 && $posted == 1 ]]; then
    status failure 'Independent checks failed or infrastructure unavailable' || echo 'failure status delivery failed; qualification remains blocked' >&2
  fi
  exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
status pending 'Running owner-pinned independent outcomes checks'
posted=1
# The installation is an owner trust boundary, not a cryptographic defense against host root.
[[ -d $suite && -f $suite/manifest.sha256 && ! -L $suite ]]
expected='run.py revision image tests/__init__.py tests/test_engine.py tests/test_queue.py tests/test_serve_apps.py'
[[ $(awk '{print $2}' "$suite/manifest.sha256" | paste -sd ' ' -) == "$expected" ]]
[[ $(find "$suite" -type l | wc -l) == 0 ]]
(cd "$suite" && sha256sum --strict -c manifest.sha256 >/dev/null)
read -r revision < "$suite/revision"; [[ $revision =~ ^[0-9a-f]{40}$ ]]
read -r image < "$suite/image"; [[ $image =~ ^sha256:[0-9a-f]{64}$ ]]
# Fetch the exact remote object, using controller credentials only for transport.
# No candidate hooks, configuration, working tree or local branch are executed.
remote=${GFLO_QUALIFICATION_REMOTE:-${API%/api/v1}/$target.git}
git init -q --bare "$work/source.git"
timeout --signal=TERM --kill-after=10 120 env GIT_TERMINAL_PROMPT=0 \
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader \
  GIT_CONFIG_VALUE_0="Authorization: token $TOKEN" \
  git -c credential.helper= -C "$work/source.git" fetch -q --depth=1 "$remote" "$sha"
[[ $(git -C "$work/source.git" rev-parse 'FETCH_HEAD^{commit}') == "$sha" ]]
git -C "$work/source.git" archive --format=tar.gz "$sha" > "$work/source.tar.gz"
rm -rf "$work/source.git"
mkdir "$work/candidate"
tar --extract --gzip --file "$work/source.tar.gz" --directory "$work/candidate" --no-same-owner --no-same-permissions
rm "$work/source.tar.gz"
# Also deny any archived Git metadata; archive extraction never supplies executable controller inputs.
[[ ! -e $work/candidate/.git ]]
chmod -R a+rX "$work/candidate"
log=$state/$sha.log
# Limit stored output and file growth, wall time and resources. timeout failure cannot promote.
set +e
(timeout --signal=TERM --kill-after=10 300 docker run --rm --init --name "$container" \
  --network none --cap-drop ALL --security-opt no-new-privileges --read-only \
  --user 65534:65534 --memory 1g --memory-swap 1g --cpus 1 --pids-limit 128 \
  --ulimit fsize=65536:65536 --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --mount "type=bind,source=$work/candidate,target=/candidate,readonly" \
  --mount "type=bind,source=$suite,target=/trusted,readonly" \
  --env PYTHONDONTWRITEBYTECODE=1 --env HOME=/tmp --workdir /tmp \
  "$image" python -I /trusted/run.py 2>&1 | head -c 1048576 > "$log")
result=$?
set -e
[[ $result == 0 ]] || { echo "Independent qualification failed; private log: $log" >&2; exit 1; }
grep -qx 'TRUSTED_OUTCOMES_COMPLETE' "$log" || { echo 'Trusted suite did not complete' >&2; exit 1; }
status success "Owner-pinned regression checks passed ($revision)"
posted=0
printf 'Independent qualification passed: %s %s\n' "$target" "$sha"
