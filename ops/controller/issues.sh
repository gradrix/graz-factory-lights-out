#!/usr/bin/env bash
# Issue loop (decision 005; protocol docs/factory-protocol.md): runs on acer (trusted controller), user timer
# gflo-issues every 2 minutes. Works on every Forgejo repository with the topic `gflo-factory`, on open issues labelled
# `factory` (the "Ask the factory" template sets it; its dropdown sets the kind when no kind label is given).
# Questions whose thread waits for the factory (no factory reply after the latest owner message) are answered on the
# rig with ops/factory/answer.py, reading the repositories and a live read-only lab view (infra_snapshot.sh, unit 23a).
# Change and app requests get one plain note until unit 23c builds them. The owner sees plain milestone comments
# (ack, queued, reply, stuck, later) and gets a phone ping only when done or when the factory needs them (decision 005,
# "Owner experience"). Factory comments carry a machine marker (<!-- gflo:KIND -->) so clients (the Forgejo UI, the
# control-plane pane) can read the state without parsing prose. Labels: `working` while it runs, `stuck` on failure,
# `web` = web tools only.
# Usage: issues.sh   Environment: FORGEJO_API, FORGEJO_TOKEN_FILE, GFLO_RIG, GFLO_RIG_HOME, GFLO_FACTORY_MODEL,
# GFLO_IGNORE_BUSY=1 (manual test while a benchmark holds the GPU), GFLO_NTFY_URLS, GFLO_NTFY_TOPIC, GFLO_NTFY_TOKEN_FILE,
# GFLO_INFRA_SNAPSHOT, PROMETHEUS_URL.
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
add_label() { as_bot -X POST "$API/repos/$1/issues/$2/labels" -d "{\"labels\":[$(label_id "$1" "$3")]}" >/dev/null || log "$1#$2 could not add label $3"; }
drop_label() { as_bot -X DELETE "$API/repos/$1/issues/$2/labels/$(label_id "$1" "$3")" >/dev/null 2>&1 || true; }
comment() {  # REPO N KIND TEXT: a factory comment with its machine marker
  # a failed post is logged and reported (exit 1), never fatal: one issue must not stop the round for the others
  as_bot -X POST "$API/repos/$1/issues/$2/comments" -d "$(jq -n --arg b "<!-- gflo:$3 -->"$'\n'"$4" '{body: $b}')" >/dev/null || { log "$1#$2 could not post a $3 comment"; return 1; }
}
log() { echo "$(date -Is) $*"; }
# Phone (decision 005 "Owner experience"): only "needs you" (high) and "done" (default), never progress.
NTFY_URLS=${GFLO_NTFY_URLS:-https://ntfy.lmgx.site}
NTFY_TOPIC=${GFLO_NTFY_TOPIC:-homelab-alerts}
NTFY_TOKEN_FILE=${GFLO_NTFY_TOKEN_FILE:-$HOME/.config/gflo/ntfy-token}
WEB=${API%/api/v1}
notify() {  # PRIORITY TITLE MESSAGE LINK: the first server that accepts gets it; failures only logged
  local token url; token=$(cat "$NTFY_TOKEN_FILE" 2>/dev/null) || { log "no ntfy token"; return 0; }
  for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Priority: $1" -H "Title: $2" -H "Click: $4" -H "Tags: factory" \
      --data-binary "$3" "$url/$NTFY_TOPIC" >/dev/null && return 0
  done
  log "ntfy failed"
}
INFRA=${GFLO_INFRA_SNAPSHOT:-$GFLO/ops/controller/infra_snapshot.sh}  # read-only lab view (unit 23a)
# The "Ask the factory" issue template (.forgejo/ISSUE_TEMPLATE/ask.yaml) asks one dropdown question; its answer
# decides the kind when the owner set no kind label.
CHANGE_CHOICE='Something changed or built'
LEASE=$RIG_HOME/.local/bin/gpu-lease  # GPU lease (unit 28); without it the old yield file and skip-while-busy apply
LEASED=$(rig "test -x $LEASE && echo 1" 2>/dev/null || true)
LEASE_WAIT_S=${GFLO_LEASE_WAIT_S:-3000}  # longer than one benchmark task (features tasks run up to ~40 min), so the handover
# is not missed between rounds; then give up this round (exit 75) and retry on the next one; the lock is not held for hours

repos() { api "$API/repos/search?q=$TOPIC&topic=true&limit=50" | jq -r '.data[].full_name'; }

thread() {  # REPO N → every comment of the issue as one JSON array; Forgejo returns at most 50 per page
  local p=1 page all='[]'
  while :; do
    page=$(api "$API/repos/$1/issues/$2/comments?limit=50&page=$p") || return 1
    all=$(jq -c --argjson a "$all" '$a + .' <<<"$page")
    [ "$(jq length <<<"$page")" -ge 50 ] || break
    p=$((p + 1))
  done
  echo "$all"
}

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
  # the model works at its registry reasoning level, as in the benchmark (rolebench cell_config): qwen4-35b refuses the
  # base level "medium" (home-lab#3 stuck on 2026-12-10)
  rig "mkdir -p $run && jq --arg m \"$MODEL\" --slurpfile r ~/gflo-mm/$sha/ops/models/registry.json '.model = \$m | .reasoning = (\$r[0].models[\$m].reasoning // .reasoning)' ~/rolebench/base.json > $run/config.json"
  ssh -o BatchMode=yes "$RIG" "cat > $run/issue.json" <<<"$issue"
  if [ "$web" = 1 ]; then
    mode=(--web)
  else
    while read -r r; do snapshot "$r" "$run/snap/${r#*/}"; snaps+=(--snapshot "${r#*/}=$run/snap/${r#*/}"); done < <(repos)
    local view; view=$(mktemp -d)  # the live lab view, taken here on the trusted side (unit 23a)
    if bash "$INFRA" "$view" >/dev/null 2>&1; then
      tar -C "$view" -c . | ssh -o BatchMode=yes "$RIG" "mkdir -p $run/snap/lab-now && tar -x -C $run/snap/lab-now"
      snaps+=(--snapshot "lab-now=$run/snap/lab-now")
    fi
    rm -r -- "$view"
  fi
  local hold=""; [ "$LEASED" = 1 ] && hold="$LEASE run --name issue:${repo//\//-}-$n --class factory --wait-max $LEASE_WAIT_S --"
  rig "cd ~/gflo-mm/$sha && $hold timeout 3600 python3 ops/factory/answer.py $run/issue.json --config $run/config.json ${snaps[*]:-} ${mode[*]:-} > $run/answer.json 2> $run/answer.log; echo \$?; cat $run/answer.json; tail -c 600 $run/answer.log >&2"
}

kind_of() {  # REPO N LABELS BODY → question | change, labelling a template request that carries no kind label yet
  local repo=$1 n=$2 labels=$3 body=$4 kind
  if grep -qx question <<<"$labels"; then echo question; return 0; fi
  if grep -qxE 'change|app' <<<"$labels"; then echo change; return 0; fi
  # the dropdown answer is the first line after its heading (not any mention of the phrase in the free text)
  kind=question; [ "$(awk '/^### What do you need\?/ {f = 1; next} f && NF {print; exit}' <<<"${body//$'\r'/}")" = "$CHANGE_CHOICE" ] && kind=change
  add_label "$repo" "$n" "$kind"
  echo "$kind"
}

handle() {  # REPO ISSUE_JSON
  local repo=$1 it=$2 n title labels comments waiting since busy issue out rc result text meta kind link web=0
  n=$(jq -r .number <<<"$it"); title=$(jq -r .title <<<"$it"); labels=$(jq -r '.labels[].name' <<<"$it")
  link="$WEB/$repo/issues/$n"
  grep -qx web <<<"$labels" && web=1
  comments=$(thread "$repo" "$n" | jq -c --arg bot "$BOT" \
    '[.[] | {user: .user.login, body, kind: (if .user.login == $bot then (.body | capture("^<!-- gflo:(?<k>[a-z]+) -->").k // "note") else "owner" end)}]') \
    || { log "$repo#$n could not read its thread, next round"; return 0; }
  # Waiting for the factory: no factory reply or stuck report after the latest owner message (the issue body counts).
  waiting=$(jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) > ([($k | rindex("reply")) // -2, ($k | rindex("stuck")) // -2] | max)' <<<"$comments")
  # The factory's comments since the latest owner message: each milestone is said once per owner message.
  since=$(jq -r '[.[].kind] as $k | (($k | rindex("owner")) // -1) as $o | $k[$o + 1:][]' <<<"$comments")
  if grep -qx working <<<"$labels"; then  # the lock is ours, so a `working` label is left over from a crashed run
    drop_label "$repo" "$n" working; log "$repo#$n cleared a stale working label"
  fi
  [ "$waiting" = true ] || return 0
  grep -qx factory-proposed <<<"$labels" && return 0  # the factory's own proposals wait for the owner to accept them
  kind=$(kind_of "$repo" "$n" "$labels" "$(jq -r '.body // ""' <<<"$it")")
  if [ "$kind" = change ]; then
    # Change and app requests are the next step (unit 23c); until then say so once, plainly, and keep the request.
    grep -qx later <<<"$since" || comment "$repo" "$n" later "Got it: this asks for something to be changed or built. The factory can answer questions today; building changes is the part being added now (plan, build on the rig, then a pull request for you to approve). This request stays open and will be picked up automatically when that lands. Nothing to do for you meanwhile." || true
    return 0
  fi
  grep -qx stuck <<<"$labels" && drop_label "$repo" "$n" stuck
  busy=""; [ -z "${GFLO_IGNORE_BUSY:-}" ] && busy=$(gpu_busy || true)
  if [ "${busy%% *}" = lease ]; then
    # GPU lease (unit 28): the answer below waits for a factory lease, which the benchmark hands over at its next
    # checkpoint (between items); say so once, then wait instead of skipping
    grep -qx queued <<<"$since" || comment "$repo" "$n" queued "Got it. The GPU is busy with a benchmark right now; it hands the GPU over when its current task ends (usually minutes, up to about 40 minutes for the longest tasks). I'll answer here then." || true
    log "$repo#$n waiting for the GPU lease"
  elif [ -n "$busy" ]; then
    busy=${busy#unleased }
    YIELD=1  # the rig queue (ops/rig_queue.sh) hands the GPU over between models while a question waits
    grep -qx queued <<<"$since" && return 0
    comment "$repo" "$n" queued "Got it. The GPU is busy with a benchmark right now (\`${busy%% *}\`); I'll answer here as soon as it is free." || true
    log "$repo#$n queued"; return 0
  elif ! grep -qxE 'ack|queued' <<<"$since"; then
    comment "$repo" "$n" ack "Got it, looking into it now. The answer will appear here, usually within a few minutes." || true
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
    if comment "$repo" "$n" reply "$text"$'\n\n'"<sub>GFLO factory · $MODEL · $meta</sub>"; then  # no "Answered" ping for a lost reply
      notify default "Answered: $title" "The factory answered $repo#$n. Reply in the thread to ask more, or close it." "$link"
      log "$repo#$n answered"
    fi
  else
    comment "$repo" "$n" stuck "I couldn't finish this one. Reply here (anything, for example \"retry\") and I'll try again."$'\n\n<details><summary>Technical details</summary>\n\n'"Exit ${rc:-?}. Error tail:"$'\n\n```\n'"$(tail -c 800 "$ERR")"$'\n```\n</details>' || true
    add_label "$repo" "$n" stuck
    notify high "Needs you: $title" "The factory got stuck on $repo#$n. Reply in the thread to retry." "$link"
    log "$repo#$n stuck rc=$rc"
  fi
}

YIELD=0
while read -r repo; do
  while read -r it; do handle "$repo" "$it"; done < <(api "$API/repos/$repo/issues?state=open&type=issues&labels=factory&limit=50" | jq -c '.[]')
done < <(repos)
# Yield flag for the rig queue: present while a question waits behind a benchmark, removed once none does.
if [ "$YIELD" = 1 ]; then rig "mkdir -p ~/rolebench/queue && touch ~/rolebench/queue/yield" || true
else rig "rm -f ~/rolebench/queue/yield" || true; fi
