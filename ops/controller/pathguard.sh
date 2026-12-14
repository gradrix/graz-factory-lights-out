#!/usr/bin/env bash
# Trusted path check (lab guard item 9, user 2026-12-09): runs on acer, outside any runner a PR could change.
# For every open PR in the guarded repositories it posts the commit status "trusted/paths" on the head commit:
# failure when an author other than the owner changes a sensitive path, success otherwise. Branch protection requires
# that status, so such a PR cannot merge even if approved. Usage: pathguard.sh [--once]  (systemd timer runs it).
set -euo pipefail
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}")
OWNER=gradrix
CONTEXT=trusted/paths
# Sensitive paths per repository (extended regular expressions on the repository-relative path).
declare -A GUARD=(
  [home-lab]='^(\.forgejo/|\.github/|\.githooks/|scripts/lint\.sh$|ansible/ansible\.cfg$|ansible/inventory|ansible/group_vars/all/vault|.*secrets?[^/]*$|.*requirements\.yml$|ansible/roles/forgejo|ansible/roles/forgejo_runner_vm/|ansible/forgejo(_runner)?\.yml$)'
  [control-plane]='^(\.forgejo/|\.github/|\.githooks/|.*secrets?[^/]*$)'
)
DEFAULT_GUARD='^(\.forgejo/|\.github/|\.githooks/|.*secrets?[^/]*$)'  # every other repository with the topic gflo-factory
BOT=factory
WORKFLOW='^\.forgejo/workflows/[^/]+\.ya?ml$'
# The name rule (a path containing "secret") is for secret material such as secrets.yml. A Python test file of the factory's
# is exempt from that rule alone: control-plane#23's tests/atoms/test_escaped_secret_redaction.py (a test that secrets are
# redacted) failed this check and cost an attempt (2026-12-14). Every other rule still applies to it.
NAME_RULE='|.*secrets?[^/]*$'
TESTFILE='(^|/)tests?/([^/]+/)*test_[^/]*\.py$'
api() { curl -sf -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' "$@"; }
# A workflow the factory wrote is not sensitive when it cannot reach beyond the untrusted runner (decision 007): every job
# runs on `untrusted`, no secret or job token is referenced and no pull_request_target trigger (it runs with the base's rights).
confined() {  # REPO SHA PATH
  local text; text=$(curl -sf -H "Authorization: token $TOKEN" "$API/repos/$OWNER/$1/raw/$3?ref=$2") || return 1
  grep -q 'runs-on:' <<<"$text" || return 1
  ! grep -E 'runs-on:' <<<"$text" | grep -qvE 'runs-on:[[:space:]]*(untrusted|\[[[:space:]]*untrusted[[:space:]]*\]|"untrusted")[[:space:]]*(#.*)?$' &&
    ! grep -qE 'secrets\.|pull_request_target|github\.token|GITHUB_TOKEN|forgejo\.token|FORGEJO_TOKEN' <<<"$text"
}
for repo in $(api "$API/repos/search?q=gflo-factory&topic=true&limit=50" | jq -r --arg o "$OWNER" '.data[] | select(.owner.login == $o) | .name'); do
  [ -n "${GUARD[$repo]:-}" ] || GUARD[$repo]=$DEFAULT_GUARD
done

for repo in "${!GUARD[@]}"; do
  api "$API/repos/$OWNER/$repo/pulls?state=open&limit=50" | jq -c '.[] | {n: .number, sha: .head.sha, by: .user.login}' |
  while read -r pr; do
    n=$(jq -r .n <<<"$pr"); sha=$(jq -r .sha <<<"$pr"); by=$(jq -r .by <<<"$pr")
    current=$(api "$API/repos/$OWNER/$repo/commits/$sha/status" | jq -r --arg c "$CONTEXT" '[.statuses[]? | select(.context == $c)][0].state // ""')
    files=(); page=1
    while :; do
      batch=$(api "$API/repos/$OWNER/$repo/pulls/$n/files?limit=50&page=$page" | jq -r '.[] | .filename, (.previous_filename // empty)')
      [ -z "$batch" ] && break
      mapfile -t -O "${#files[@]}" files <<<"$batch"; page=$((page + 1))
    done
    hits=$(printf '%s\n' "${files[@]}" | grep -E "${GUARD[$repo]}" | sort -u || true)
    if [ "$by" = "$BOT" ] && [ -n "$hits" ]; then  # factory workflows confined to the untrusted runner pass
      kept=""
      structural=${GUARD[$repo]//"$NAME_RULE"/}
      while read -r f; do
        if [[ $f =~ $WORKFLOW ]] && confined "$repo" "$sha" "$f"; then continue; fi
        if [[ $f =~ $TESTFILE ]] && ! grep -qE "$structural" <<<"$f"; then continue; fi
        kept+="$f"$'\n'
      done <<<"$hits"
      hits=$(grep -v '^$' <<<"$kept" || true)
    fi
    if [ "$by" = "$OWNER" ] || [ -z "$hits" ]; then
      state=success; desc="no sensitive paths changed by $by"
    else
      state=failure; desc="sensitive paths need an owner change: $(tr '\n' ' ' <<<"$hits" | cut -c1-120)"
    fi
    [ "$state" = "$current" ] && continue
    api -X POST "$API/repos/$OWNER/$repo/statuses/$sha" \
      -d "$(jq -n --arg s "$state" --arg c "$CONTEXT" --arg d "$desc" '{state: $s, context: $c, description: $d}')" >/dev/null
    echo "$(date -Is) $repo#$n $sha $state: $desc"
  done
done
