#!/usr/bin/env bash
# Benchmark steward (unit 25, user 2026-12-10: "smartly proceed and not waste GPU idle time or drift somewhere we don't
# know"). A user timer on acer runs this every 2 hours. A cheap probe of the rig queue decides whether an agent session is
# needed; only then a headless Claude Code session reads the results and the plan and writes the next jobs
# (ops/controller/steward-prompt.md). Every session ends with a status line that goes to the phone (ntfy); two failed
# sessions in a row pause the steward and page. The queue itself keeps running either way.
#
#   steward.sh            probe, and run a session if needed
#   steward.sh --probe    print the probe and the decision, run nothing
#   steward.sh --force    run a session whatever the probe says
# Pause: touch ~/.config/gflo/steward-paused (the steward does it itself after two failures); resume: remove the file.
set -uo pipefail
REPO=${GFLO_REPO:-$HOME/repos/gflo}
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
STATE=${GFLO_STEWARD_STATE:-$HOME/.local/state/gflo-steward}
CONF=${GFLO_STEWARD_CONF:-$HOME/.config/gflo}
NTFY_URLS=${GFLO_NTFY_URLS:-https://ntfy.lmgx.site}
NTFY_TOPIC=${GFLO_NTFY_TOPIC:-homelab-alerts}
PLAN_AHEAD_MIN=${GFLO_PLAN_AHEAD_MIN:-360}   # plan the next stage when less GPU work than this is queued
LOW_QUEUE_COOLDOWN_S=${GFLO_LOW_QUEUE_COOLDOWN_S:-43200}  # a short queue starts a session at most this often (an idle GPU can be on purpose)
DAILY_S=86400                                 # a review session at least once a day, so drift is seen
SESSION_TIMEOUT=${GFLO_STEWARD_TIMEOUT:-7200}
mkdir -p "$STATE/sessions"

notify() {  # notify PRIORITY TITLE MESSAGE: the first server that accepts gets it; failures only logged
  local token; token=$(cat "$CONF/ntfy-token" 2>/dev/null) || { echo "no ntfy token"; return 0; }
  for url in $NTFY_URLS; do
    curl -fsS -m 20 -H "Authorization: Bearer $token" -H "Priority: $1" -H "Title: $2" -H "Tags: robot" \
      --data-binary "$3" "$url/$NTFY_TOPIC" >/dev/null && return 0
  done
  echo "ntfy failed"
}

# probe: one line of facts from the rig, `key=value` pairs
probe() {  # the script goes to bash on stdin: the rig's login shell (zsh) aborts on a glob that matches nothing
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$RIG" bash -s <<'EOF'
Q=~/rolebench/queue
alive=0; [ -f $Q/queue.pid ] && kill -0 $(cat $Q/queue.pid) 2>/dev/null && alive=1
pending=0; for j in $Q/jobs/*.sh; do [ -f "$j" ] || continue; e=$(sed -n "s/^# eta_min: *\([0-9]*\).*/\1/p" "$j" | head -1); pending=$((pending + ${e:-60})); done
echo "alive=$alive stop=$([ -f $Q/STOP ] && echo 1 || echo 0) jobs=$(ls $Q/jobs/*.sh 2>/dev/null | wc -l) pending_min=$pending done=$(ls $Q/done | wc -l) failed=$(ls $Q/failed | wc -l)"
EOF
}

decide() {  # decide PROBE: prints the reason to run a session, or nothing
  local p="$1" last_failed last_session now
  eval "$p"
  last_failed=$(cat "$STATE/failed_seen" 2>/dev/null || echo 0)
  last_session=$(cat "$STATE/last_session" 2>/dev/null || echo 0)
  now=$(date +%s)
  if [ "$failed" -gt "$last_failed" ]; then echo "a job failed"; return; fi
  if [ "$alive" = 0 ] && [ "$stop" = 0 ]; then echo "the queue is not running"; return; fi
  if [ "$stop" = 0 ] && [ "$pending_min" -lt "$PLAN_AHEAD_MIN" ] && [ $((now - last_session)) -ge $LOW_QUEUE_COOLDOWN_S ]; then echo "less than $((PLAN_AHEAD_MIN / 60)) h of GPU work queued"; return; fi
  if [ $((now - last_session)) -ge $DAILY_S ]; then echo "daily review"; return; fi
}

exec 9>"$STATE/lock"
flock -n 9 || { echo "another steward run is active"; exit 0; }
[ -f "$CONF/steward-paused" ] && [ "${1:-}" != --force ] && { echo "paused ($CONF/steward-paused)"; exit 0; }

FACTS_FORMAT='^alive=[01] stop=[01] jobs=[0-9]+ pending_min=[0-9]+ done=[0-9]+ failed=[0-9]+$'
facts=$(probe) || { rc=$?; [ $rc = 255 ] && echo "rig unreachable" || echo "rig probe failed (exit $rc)"; n=$(( $(cat "$STATE/unreachable" 2>/dev/null || echo 0) + 1 )); echo $n > "$STATE/unreachable"
  [ $n -eq 3 ] && notify high "GFLO steward: rig unreachable" "Three probes in a row (6 h) could not reach $RIG."; exit 0; }
rm -f "$STATE/unreachable"
[[ $facts =~ $FACTS_FORMAT ]] || { echo "unexpected probe output"; notify high "GFLO steward: bad probe" "The rig queue probe returned something unexpected; no session started."; exit 1; }
reason=$(decide "$facts")
[ "${1:-}" = --force ] && reason=${reason:-forced}
echo "$(date '+%F %T') $facts -> ${reason:-no session}" >> "$STATE/probe.log"
if [ "${1:-}" = --probe ]; then echo "$facts"; echo "session: ${reason:-no}"; exit 0; fi
[ -n "$reason" ] || exit 0

stamp=$(date +%Y%m%d-%H%M)
log="$STATE/sessions/$stamp.jsonl"
prompt="$(cat "$REPO/ops/controller/steward-prompt.md")

Why this session was started: $reason. Probe: $facts. Previous session summaries: $STATE/summary.log (last lines). Write your final status line to $STATE/status."
rm -f "$STATE/status"
cd "$REPO" || exit 1
timeout "$SESSION_TIMEOUT" claude -p "$prompt" --permission-mode bypassPermissions --output-format stream-json --verbose \
  > "$log" 2> "$STATE/sessions/$stamp.err" < /dev/null
rc=$?
status=$(grep '^STEWARD: \(ok\|attention\)' "$STATE/status" 2>/dev/null | tail -1)
date +%s > "$STATE/last_session"
eval "$facts"; echo "$failed" > "$STATE/failed_seen"
if [ $rc -ne 0 ] || [ -z "$status" ]; then
  n=$(( $(cat "$STATE/failures" 2>/dev/null || echo 0) + 1 )); echo $n > "$STATE/failures"
  echo "$(date '+%F %T') session $stamp FAILED rc=$rc (failure $n)" >> "$STATE/summary.log"
  if [ $n -ge 2 ]; then
    touch "$CONF/steward-paused"
    notify urgent "GFLO steward paused" "Two steward sessions in a row failed (last rc=$rc, log $log on acer). The rig queue keeps running; planning is paused until $CONF/steward-paused is removed."
  else
    notify high "GFLO steward session failed" "rc=$rc ($reason). Log: $log on acer. Will retry at the next probe."
  fi
  exit 1
fi
rm -f "$STATE/failures"
echo "$(date '+%F %T') session $stamp ($reason): ${status#STEWARD: }" >> "$STATE/summary.log"
case $status in
  "STEWARD: ok"*) notify low "GFLO steward" "${status#STEWARD: ok}" ;;
  *) notify high "GFLO steward needs you" "${status#STEWARD: }" ;;
esac
