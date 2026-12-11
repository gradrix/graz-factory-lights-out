#!/usr/bin/env bash
# Hybrid master for a last attempt (owner 2026-12-11: the factory should try harder before asking; product decision 006:
# a frontier master on top, local models doing the volume). Runs on acer: Codex CLI reads the target repository and the
# earlier attempts and answers with a step plan; the local factory then builds it step by step on the rig
# (request.py --plan; the engine checks the plan like its own planner's and plans locally when it fails the checks).
#
#   ops/factory/master_plan.sh REPO REQUEST_FILE EARLIER_JSON OUT_JSON
#
# REPO: OWNER/NAME on Forgejo. The checkout has vault files emptied and secret-looking files removed (hosted models may
# see private code, never secrets: owner 2026-12-10). Codex runs in a container whose only way out is a proxy that
# passes TLS to OpenAI hosts (ops/benchmark/codex-egress.squid.conf), with the owner's ChatGPT login copied in per run.
# The workspace is mounted read-only (Codex's own sandbox does not work inside a container, as in codex_arm.sh).
# Writes OUT_JSON ({steps, dependencies, different}) and exits 0, or exits 1 with the reason on stderr.
set -euo pipefail
REPO=$1 REQUEST=$2 EARLIER=$3 OUT=$4
HERE=$(cd "$(dirname "$0")/../.." && pwd)
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN_FILE=${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}
MODEL=${GFLO_MASTER_MODEL:-gpt-6.1-sol} EFFORT=${GFLO_MASTER_EFFORT:-medium} TIMEOUT_MIN=${GFLO_MASTER_TIMEOUT_MIN:-20}
IMAGE=${GFLO_EXTERNAL_IMAGE:-python:3.12}
SQUID=ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029
DOCKER=${GFLO_DOCKER:-docker}

work=$(mktemp -d "${TMPDIR:-/tmp}/gflo-master.XXXXXX")
egress=gflo-master-egress-$$
cleanup() { $DOCKER rm -f "$egress" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT

# the repository as the factory sees it: main, no vault contents, no secret-looking files
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: token $(cat "$TOKEN_FILE")" \
  git clone -q --depth 1 --branch main "${API%/api/v1}/$REPO.git" "$work/workspace" 2>/dev/null ||
  { echo "could not clone $REPO" >&2; exit 1; }  # the token in the environment, never on a command line
rm -rf "$work/workspace/.git"
grep -rlZ --exclude-dir=.git '^\$ANSIBLE_VAULT;' "$work/workspace" 2>/dev/null | xargs -0 -r truncate -s 0 || true  # none found: fine
find "$work/workspace" -type f \( \( -name '.env*' ! -name '.env.example' \) -o -name '*.pem' -o -name '*.key' -o -name 'id_rsa*' \
  -o -name 'id_ed25519*' -o -iname '*vault*.yml' -o -name 'credentials*.json' -o -name '*secret*' \) -delete

cat > "$work/prompt.txt" <<EOF
You plan a change; you do not edit files. The repository is in /workspace: read whatever you need, change nothing.
A small local coding model will carry out your plan one step at a time, each step on top of the previous steps'
accepted work, and each step must leave the test suite passing. Earlier attempts at this same request failed as
described in the JSON below: find their real cause in the code and plan around it.

Answer with exactly one JSON object and nothing else:
{"steps": [{"id": a short name (letters, digits, . _ -), "objective": a self-contained instruction for that step,
naming files and functions}], "dependencies": [PyPI requirement strings the change needs that the project does not
declare; [] when none], "different": one or two sentences on what this plan does differently from the earlier
attempts and why that avoids their failures}.
Use 1 to 6 small steps. Steps cannot edit dependency manifests (pyproject.toml, requirements*.txt). Do not plan an
end-to-end test step: one is appended automatically.

The request:
$(cat "$REQUEST")

Earlier attempts:
$(cat "$EARLIER")
EOF

$DOCKER network inspect gflo-codex >/dev/null 2>&1 ||
  $DOCKER network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated gflo-codex >/dev/null
$DOCKER network inspect gflo-codex-out >/dev/null 2>&1 || $DOCKER network create gflo-codex-out >/dev/null
$DOCKER run -d --name "$egress" --network gflo-codex-out --ulimit nofile=65536 \
  -v "$HERE/ops/benchmark/codex-egress.squid.conf:/etc/squid/squid.conf:ro" "$SQUID" >/dev/null
$DOCKER network connect gflo-codex "$egress"

mkdir -m 700 "$work/codex-home"
install -m 600 ~/.codex/auth.json "$work/codex-home/auth.json"
printf 'model = "%s"\nmodel_reasoning_effort = "%s"\napproval_policy = "never"\n' "$MODEL" "$EFFORT" > "$work/codex-home/config.toml"
codex=$(command -v codex || true)  # the loop's systemd PATH has no ~/.local/bin (2026-12-11: "codex" not found)
[ -n "$codex" ] || codex=$HOME/.local/bin/codex
[ -x "$codex" ] || { echo "codex not found" >&2; exit 1; }
codex_bin=$(dirname "$(readlink -f "$codex")")
rc=0
timeout --kill-after=60 "$((TIMEOUT_MIN * 60))" $DOCKER run --rm -i --name "gflo-master-$$" \
  --user "$(id -u):$(id -g)" --memory 4g --cpus 2 --pids-limit 512 --network gflo-codex \
  -e HTTPS_PROXY="http://$egress:3128" -e HTTP_PROXY="http://$egress:3128" -e NO_PROXY= \
  -e HOME=/tmp/home -e CODEX_HOME=/codex-home -e PATH=/opt/codex/bin:/usr/local/bin:/usr/bin:/bin \
  -v "$codex_bin:/opt/codex/bin:ro" -v "$work/codex-home:/codex-home" -v "$work/workspace:/workspace:ro" -w /workspace \
  --tmpfs /tmp:rw,size=512m "$IMAGE" \
  codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --ephemeral -C /workspace -o /codex-home/last.md - \
  < "$work/prompt.txt" > "$work/events.log" 2>&1 || rc=$?
# a refreshed login is kept when the host copy did not change meanwhile (as in ops/benchmark/codex_arm.sh)
if [ -f "$work/codex-home/auth.json" ] && ! cmp -s "$work/codex-home/auth.json" ~/.codex/auth.json &&
   jq -e '.tokens.refresh_token | type == "string" and length > 0' "$work/codex-home/auth.json" >/dev/null 2>&1; then
  install -m 600 "$work/codex-home/auth.json" ~/.codex/auth.json.gflo-new && mv ~/.codex/auth.json.gflo-new ~/.codex/auth.json
fi
[ "$rc" = 0 ] || { echo "codex exited $rc: $(tail -c 400 "$work/events.log")" >&2; exit 1; }
# the answer: the JSON object in the last message (a fenced block is unwrapped)
answer=$(sed -e '/^```/d' "$work/codex-home/last.md" 2>/dev/null) || answer=""
jq -e 'type == "object" and (.steps | type == "array" and length > 0) and (.different | type == "string")' <<<"$answer" >/dev/null 2>&1 ||
  { echo "the master's answer is not a plan: $(head -c 300 <<<"$answer")" >&2; exit 1; }
jq '{steps, dependencies: (.dependencies // []), different}' <<<"$answer" > "$OUT"
