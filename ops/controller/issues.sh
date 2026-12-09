#!/usr/bin/env bash
# Issue loop v1 (decision 005): runs on acer (trusted controller) every 2 minutes, user timer gflo-issues.
# Picks up open issues labelled `factory` + `question` in the guarded repositories whose thread is waiting for the
# factory (no comment yet, or the latest comment is not the factory's), answers them on the rig with
# ops/factory/answer.py, and posts the reply as the `factory` account. Labels show the state on the board:
# `working` while it runs, `stuck` when it failed (with the reason in the thread). `web` switches the researcher to web
# tools only (no lab snapshots). While the model comparison or another benchmark holds the GPU, it posts one
# "queued" note and waits. Usage: issues.sh   (no arguments; FORGEJO_TOKEN_FILE overrides the token)
set -euo pipefail
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}")
OWNER=gradrix
REPOS=(home-lab control-plane)
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
MODEL=${GFLO_FACTORY_MODEL:-qwen4-35b}  # researcher model until the role comparison picks one
RIG_HOME=${GFLO_RIG_HOME:-/home/gradrix}
GFLO=$(cd "$(dirname "$0")/../.." && pwd)
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/gflo-issues.lock"; flock -n 9 || exit 0

api() { curl -sf -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' "$@"; }
as_factory() { api -H 'Sudo: factory' "$@"; }
label_id() { api "$API/repos/$OWNER/$1/labels?limit=50" | jq -r --arg n "$2" '.[] | select(.name == $n) | .id'; }
add_label() { as_factory -X POST "$API/repos/$OWNER/$1/issues/$2/labels" -d "{\"labels\":[$(label_id "$1" "$3")]}" >/dev/null; }
drop_label() { as_factory -X DELETE "$API/repos/$OWNER/$1/issues/$2/labels/$(label_id "$1" "$3")" >/dev/null || true; }
comment() { as_factory -X POST "$API/repos/$OWNER/$1/issues/$2/comments" -d "$(jq -n --arg b "$3" '{body: $b}')" >/dev/null; }
ERR=${XDG_RUNTIME_DIR:-/tmp}/gflo-issues.err
log() { echo "$(date -Is) $*"; }

gpu_busy() {  # a benchmark or Harbor job on the rig (rig metrics, written every 30 s)
  ssh -o BatchMode=yes "$RIG" "grep -E '^gflo_job\\{kind=\"(rolebench|harbor|skillsearch)\"' /var/lib/prometheus/node-exporter/gflo.prom" 2>/dev/null | head -1
}

code_on_rig() {  # this checkout's committed code, once per commit, as the rig's other runs use it
  local sha; sha=$(git -C "$GFLO" rev-parse --short HEAD)
  if ! ssh -o BatchMode=yes "$RIG" "test -d ~/gflo-mm/$sha/ops/factory"; then
    git -C "$GFLO" archive HEAD | ssh -o BatchMode=yes "$RIG" "mkdir -p ~/gflo-mm/$sha && tar -x -C ~/gflo-mm/$sha"
  fi
  echo "$sha"
}

snapshot() {  # main of a Forgejo repository on the rig, encrypted vault files replaced by placeholders
  local repo=$1 dir=$2
  api "$API/repos/$OWNER/$repo/archive/main.tar.gz" | ssh -o BatchMode=yes "$RIG" \
    "rm -rf $dir && mkdir -p $dir && tar -xz -C $dir --strip-components=1 && grep -rlZ '^.ANSIBLE_VAULT' $dir | xargs -0 -r truncate -s 0"
}

answer() {
  local repo=$1 n=$2 issue=$3 labels=$4 sha mode run snaps=()
  sha=$(code_on_rig)
  run="$RIG_HOME/factory/runs/$repo-$n-$(date +%s)"
  ssh -o BatchMode=yes "$RIG" "mkdir -p $run && jq '.model = \"$MODEL\"' ~/rolebench/base.json > $run/config.json"
  ssh -o BatchMode=yes "$RIG" "cat > $run/issue.json" <<<"$issue"
  if grep -qx web <<<"$labels"; then
    mode=(--web)
  else
    mode=()
    for r in "${REPOS[@]}"; do snapshot "$r" "$run/snap/$r"; snaps+=(--snapshot "$r=$run/snap/$r"); done
  fi
  ssh -o BatchMode=yes "$RIG" "cd ~/gflo-mm/$sha && timeout 3600 python3 ops/factory/answer.py $run/issue.json --config $run/config.json ${snaps[*]} ${mode[*]:-} > $run/answer.json 2> $run/answer.log; echo \$?; cat $run/answer.json; tail -c 600 $run/answer.log >&2"
}

for repo in "${REPOS[@]}"; do
  api "$API/repos/$OWNER/$repo/issues?state=open&type=issues&labels=factory,question&limit=50" |
    jq -c '.[] | {n: .number, title, body, labels: [.labels[].name]}' |
  while read -r it; do
    n=$(jq -r .n <<<"$it"); labels=$(jq -r '.labels[]' <<<"$it")
    comments=$(api "$API/repos/$OWNER/$repo/issues/$n/comments?limit=100" | jq -c '[.[] | {user: .user.login, body}]')
    last=$(jq -r '.[-1].user // ""' <<<"$comments")
    queued=$(jq -r '.[-1].body // "" | startswith("Queued:")' <<<"$comments")
    [ "$last" = factory ] && [ "$queued" = false ] && continue  # waiting for the owner
    if grep -qx stuck <<<"$labels"; then [ -z "$last" ] && continue; drop_label "$repo" "$n" stuck; fi
    busy=""; [ -z "${GFLO_IGNORE_BUSY:-}" ] && busy=$(gpu_busy || true)  # GFLO_IGNORE_BUSY=1: manual test runs
    if [ -n "$busy" ]; then
      [ "$queued" = true ] && continue
      comment "$repo" "$n" "Queued: the rig's GPU is busy with a benchmark (\`${busy%% *}\`). I'll answer as soon as it is free."
      log "$repo#$n queued ($busy)"; continue
    fi
    add_label "$repo" "$n" working; log "$repo#$n answering"
    issue=$(jq -n --arg repo "$repo" --argjson it "$it" --argjson c "$comments" \
      '{repo: $repo, number: $it.n, title: $it.title, body: $it.body, comments: [$c[] | select(.body | startswith("Queued:") | not)]}')
    out=$(answer "$repo" "$n" "$issue" "$labels" 2>"$ERR") || true
    rc=$(head -1 <<<"$out"); result=$(tail -n +2 <<<"$out")
    text=$(jq -r '.answer // empty' <<<"$result" 2>/dev/null || true)
    drop_label "$repo" "$n" working
    if [ "$rc" = 0 ] && [ -n "$text" ]; then
      meta=$(jq -r '"researcher · \(.mode) tools · \(.calls) tool calls · \(.seconds) s\(if .forced then " · answered at the tool budget" else "" end)"' <<<"$result")
      comment "$repo" "$n" "$text"$'\n\n'"<sub>GFLO factory · $MODEL · $meta</sub>"
      log "$repo#$n answered"
    else
      comment "$repo" "$n" "I could not answer this (exit ${rc:-?}). Error tail:"$'\n\n```\n'"$(tail -c 800 "$ERR")"$'\n```\n'"Comment again to retry."
      add_label "$repo" "$n" stuck; log "$repo#$n stuck rc=$rc"
    fi
  done
done
