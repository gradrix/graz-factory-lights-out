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
api() { curl -sf -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' "$@"; }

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
