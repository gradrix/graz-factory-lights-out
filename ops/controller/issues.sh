#!/usr/bin/env bash
# Issue loop (decision 005; protocol docs/factory-protocol.md): runs on acer (trusted controller), user timer
# gflo-issues every 2 minutes. Works on every Forgejo repository with the topic `gflo-factory`: open issues labelled
# `factory` + `question` whose thread waits for the factory (no factory reply after the latest owner comment) are
# answered on the rig with ops/factory/answer.py and the reply is posted as the `factory` account. Factory comments
# carry a machine marker (<!-- gflo:KIND -->) so clients (the Forgejo UI, the control-plane pane) can read the state
# without parsing prose. Labels: `working` while it runs, `stuck` on failure, `web` = web tools only.
# Usage: issues.sh   Environment: FORGEJO_API, FORGEJO_TOKEN_FILE, GFLO_RIG, GFLO_RIG_HOME, GFLO_FACTORY_MODEL,
# GFLO_IGNORE_BUSY=1 (manual test while a benchmark holds the GPU).
set -euo pipefail
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN=$(cat "${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}")
TOPIC=gflo-factory
BOT=factory
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
RIG_HOME=${GFLO_RIG_HOME:-/home/gradrix}
MODEL=${GFLO_FACTORY_MODEL:-qwen4-35b}  # researcher model until the role comparison picks one
GFLO=$(cd "$(dirname "$0")/../.." && pwd)
STATE=${XDG_RUNTIME_DIR:-/tmp}
ERR=$STATE/gflo-issues.err
exec 9>"$STATE/gflo-issues.lock"; flock -n 9 || exit 0

api() { curl -sf -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' "$@"; }
as_bot() { api -H "Sudo: $BOT" "$@"; }
rig() { ssh -n -o BatchMode=yes "$RIG" "$@"; }  # -n: never read the caller's stdin
label_id() { api "$API/repos/$1/labels?limit=50" | jq -r --arg n "$2" '.[] | select(.name == $n) | .id'; }
add_label() { as_bot -X POST "$API/repos/$1/issues/$2/labels" -d "{\"labels\":[$(label_id "$1" "$3")]}" >/dev/null; }
drop_label() { as_bot -X DELETE "$API/repos/$1/issues/$2/labels/$(label_id "$1" "$3")" >/dev/null 2>&1 || true; }
comment() {  # REPO N KIND TEXT: a factory comment with its machine marker
  as_bot -X POST "$API/repos/$1/issues/$2/comments" -d "$(jq -n --arg b "<!-- gflo:$3 -->"$'\n'"$4" '{body: $b}')" >/dev/null
}
log() { echo "$(date -Is) $*"; }
LEASE=$RIG_HOME/.local/bin/gpu-lease  # GPU lease (unit 28); without it the old yield file and skip-while-busy apply
LEASED=$(rig "test -x $LEASE && echo 1" 2>/dev/null || true)
LEASE_WAIT_S=${GFLO_LEASE_WAIT_S:-1500}  # then give up this round (exit 75) and retry on the next one; the lock is not held for hours

repos() { api "$API/repos/search?q=$TOPIC&topic=true&limit=50" | jq -r '.data[].full_name'; }

gpu_busy() {  # "lease NAME" (the gpu-lease holder, unit 28) or "unleased JOB" (a job in the rig metrics with no lease)
  local holder="" job=""
  [ "$LEASED" = 1 ] && holder=$(rig "$LEASE status" | jq -r '.holder.name // empty' || true)
  if [ -n "$holder" ]; then echo "lease $holder"; return 0; fi
  # a benchmark, Harbor or gflo worker job on the rig (rig metrics, written every 30 s); gflo covers the model gate.
  # Seen with no lease holder, it is a GPU user outside the lease (a hand-started gate, an old queue): skip as before.
  job=$(rig "grep -E '^gflo_job\\{kind=\"(rolebench|harbor|skillsearch|gflo)\"' /var/lib/prometheus/node-exporter/gflo.prom" 2>/dev/null | head -1 || true)
  if [ -n "$job" ]; then echo "unleased $job"; fi
  return 0
}

code_on_rig() {  # this checkout's committed code, once per commit, as the rig's other runs use it
  local sha; sha=$(git -C "$GFLO" rev-parse --short HEAD)
  if ! rig "test -d ~/gflo-mm/$sha/ops/factory"; then
    git -C "$GFLO" archive HEAD | ssh -o BatchMode=yes "$RIG" "mkdir -p ~/gflo-mm/$sha && tar -x -C ~/gflo-mm/$sha"
  fi
  echo "$sha"
}

snapshot() {  # main of a Forgejo repository on the rig; encrypted vault files emptied
  local repo=$1 dir=$2
  api "$API/repos/$repo/archive/main.tar.gz" | ssh -o BatchMode=yes "$RIG" \
    "rm -rf $dir && mkdir -p $dir && tar -xz -C $dir --strip-components=1 && grep -rlZ '^.ANSIBLE_VAULT' $dir | xargs -0 -r truncate -s 0"
}

answer() {  # REPO N ISSUE_JSON WEB(0|1) → "rc\n{result json}"
  local repo=$1 n=$2 issue=$3 web=$4 sha run r snaps=() mode=()
  sha=$(code_on_rig)
  run="$RIG_HOME/factory/runs/${repo//\//-}-$n-$(date +%s)"
  rig "mkdir -p $run && jq '.model = \"$MODEL\"' ~/rolebench/base.json > $run/config.json"
  ssh -o BatchMode=yes "$RIG" "cat > $run/issue.json" <<<"$issue"
  if [ "$web" = 1 ]; then
    mode=(--web)
  else
    while read -r r; do snapshot "$r" "$run/snap/${r#*/}"; snaps+=(--snapshot "${r#*/}=$run/snap/${r#*/}"); done < <(repos)
  fi
  local hold=""; [ "$LEASED" = 1 ] && hold="$LEASE run --name issue:${repo//\//-}-$n --class factory --wait-max $LEASE_WAIT_S --"
  rig "cd ~/gflo-mm/$sha && $hold timeout 3600 python3 ops/factory/answer.py $run/issue.json --config $run/config.json ${snaps[*]:-} ${mode[*]:-} > $run/answer.json 2> $run/answer.log; echo \$?; cat $run/answer.json; tail -c 600 $run/answer.log >&2"
}

handle() {  # REPO ISSUE_JSON
  local repo=$1 it=$2 n labels comments waiting queued busy issue out rc result text meta web=0
  n=$(jq -r .number <<<"$it"); labels=$(jq -r '.labels[].name' <<<"$it")
  grep -qx web <<<"$labels" && web=1
  comments=$(api "$API/repos/$repo/issues/$n/comments?limit=100" | jq -c --arg bot "$BOT" \
    '[.[] | {user: .user.login, body, kind: (if .user.login == $bot then (.body | capture("^<!-- gflo:(?<k>[a-z]+) -->").k // "note") else "owner" end)}]')
  # Waiting for the factory: no factory reply or stuck report after the latest owner message (the issue body counts).
  waiting=$(jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) > ([($k | rindex("reply")) // -2, ($k | rindex("stuck")) // -2] | max)' <<<"$comments")
  if grep -qx working <<<"$labels"; then  # the lock is ours, so a `working` label is left over from a crashed run
    drop_label "$repo" "$n" working; log "$repo#$n cleared a stale working label"
  fi
  [ "$waiting" = true ] || return 0
  grep -qx stuck <<<"$labels" && drop_label "$repo" "$n" stuck
  busy=""; [ -z "${GFLO_IGNORE_BUSY:-}" ] && busy=$(gpu_busy || true)
  if [ "${busy%% *}" = lease ]; then
    # GPU lease (unit 28): the answer below waits for a factory lease, which the benchmark hands over at its next
    # checkpoint (between items); say so once, then wait instead of skipping
    queued=$(jq -r '.[-1].kind // "" | . == "queued"' <<<"$comments")
    [ "$queued" = true ] || comment "$repo" "$n" queued "Queued: the rig's GPU is busy (\`${busy#lease }\`). Benchmarks hand it over between items (usually minutes; a long item or an older job can take longer); I'll answer then."
    log "$repo#$n waiting for the GPU lease"
  elif [ -n "$busy" ]; then
    busy=${busy#unleased }
    YIELD=1  # the rig queue (ops/rig_queue.sh) hands the GPU over between models while a question waits
    queued=$(jq -r '.[-1].kind // "" | . == "queued"' <<<"$comments")
    [ "$queued" = true ] && return 0
    comment "$repo" "$n" queued "Queued: the rig's GPU is busy with a benchmark (\`${busy%% *}\`). I'll answer as soon as it is free."
    log "$repo#$n queued"; return 0
  fi
  add_label "$repo" "$n" working; log "$repo#$n answering"
  issue=$(jq -n --arg repo "$repo" --argjson it "$it" --argjson c "$comments" \
    '{repo: $repo, number: $it.number, title: $it.title, body: $it.body,
      comments: [$c[] | select(.kind == "owner" or .kind == "reply") | {user, body: (.body | sub("^<!-- gflo:[a-z]+ -->\n"; ""))}]}')
  out=$(answer "$repo" "$n" "$issue" "$web" 2>"$ERR") || true
  rc=$(head -1 <<<"$out"); result=$(tail -n +2 <<<"$out")
  text=$(jq -r '.answer // empty' <<<"$result" 2>/dev/null || true)
  drop_label "$repo" "$n" working
  if [ "$rc" = 75 ] && [ "$LEASED" = 1 ]; then  # the GPU was not handed over in time: still queued, retry next round
    log "$repo#$n no GPU lease within ${LEASE_WAIT_S}s, retrying later"; return 0
  fi
  if [ "$rc" = 0 ] && [ -n "$text" ]; then
    meta=$(jq -r '"researcher · \(.mode) tools · \(.calls) tool calls · \(.seconds) s\(if .forced then " · answered at the tool budget" else "" end)"' <<<"$result")
    comment "$repo" "$n" reply "$text"$'\n\n'"<sub>GFLO factory · $MODEL · $meta</sub>"
    log "$repo#$n answered"
  else
    comment "$repo" "$n" stuck "I could not answer this (exit ${rc:-?}). Error tail:"$'\n\n```\n'"$(tail -c 800 "$ERR")"$'\n```\n'"Comment again to retry."
    add_label "$repo" "$n" stuck; log "$repo#$n stuck rc=$rc"
  fi
}

YIELD=0
while read -r repo; do
  while read -r it; do handle "$repo" "$it"; done < <(api "$API/repos/$repo/issues?state=open&type=issues&labels=factory,question&limit=50" | jq -c '.[]')
done < <(repos)
# Yield flag for the rig queue: present while a question waits behind a benchmark, removed once none does.
if [ "$YIELD" = 1 ]; then rig "mkdir -p ~/rolebench/queue && touch ~/rolebench/queue/yield" || true
else rig "rm -f ~/rolebench/queue/yield" || true; fi
