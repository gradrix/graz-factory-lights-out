#!/bin/bash
# Benchmark job queue on the rig (unit 25). Runs $Q/jobs/*.sh in name order, one at a time, for as long as it lives;
# the agent (and later the factory) appends jobs, and a job may append the next one itself from the standings of the
# previous stage (ops/benchmark/standings.py), so the plan advances without anyone watching.
#
#   nohup ops/rig_queue.sh >/dev/null 2>&1 &     (on the rig; one copy: $Q/queue.pid)
#
# A finished job moves to done/ (exit 0) or failed/ (anything else), its output in logs/. The queue then takes the next.
# Files that steer it: $Q/STOP ends it after the current job; $Q/yield (written by the issue loop on acer when a factory
# question waits) holds the next model until it is removed, so questions do not wait days behind benchmarks. With
# gpu-lease installed (unit 28) each job runs under a batch lease and gives way at its checkpoints (between items).
Q=${GFLO_QUEUE:-$HOME/rolebench/queue}
LEASE=${GPU_LEASE_BIN:-$HOME/.local/bin/gpu-lease}
mkdir -p "$Q/jobs" "$Q/done" "$Q/failed" "$Q/logs"
if [ -f "$Q/queue.pid" ] && kill -0 "$(cat "$Q/queue.pid")" 2>/dev/null; then
  echo "queue already running (pid $(cat "$Q/queue.pid"))"; exit 1
fi
[ -f "$Q/STOP" ] && { echo "$Q/STOP exists (left from the last stop): remove it to start"; rm -f "$Q/queue.pid"; exit 1; }
echo $$ > "$Q/queue.pid"
log() { echo "$(date '+%F %T') $*" >> "$Q/queue.log"; }
log "queue start pid $$"
while [ ! -f "$Q/STOP" ]; do
  job=$(ls "$Q/jobs"/*.sh 2>/dev/null | sort | head -1)
  if [ -z "$job" ]; then sleep 120; continue; fi
  name=$(basename "$job" .sh)
  log "start $name"
  if [ -x "$LEASE" ]; then  # the GPU lease (unit 28): stricter requests get the GPU at the job's next checkpoint
    GFLO_QUEUE=$Q "$LEASE" run --name "queue:$name" --class batch -- bash "$job" > "$Q/logs/$name.log" 2>&1
  else
    GFLO_QUEUE=$Q bash "$job" > "$Q/logs/$name.log" 2>&1
  fi
  rc=$?
  if [ $rc -eq 0 ]; then mv "$job" "$Q/done/"; else mv "$job" "$Q/failed/"; fi
  log "end $name exit $rc"
done
log "queue stop (STOP file)"
rm -f "$Q/queue.pid"
