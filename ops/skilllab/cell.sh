#!/usr/bin/env bash
# One skills-lab cell on the rig (unit 31): an arm (skill directories, or none) on a fixed task list, every task run K
# times by the Pi agent through Harbor, the model reached only through the GPU relay. Writes OUT/jobs/<task>/ (Harbor),
# OUT/done/<task>, OUT/calls.jsonl (relay), OUT/rows.jsonl (lab.py rows) and OUT/cell.json; the last line of
# OUT/harbor.log is "cell ARM exit RC, N rows".
#
#   cell.sh --arm NAME --tasks FILE --out DIR [--k 3] [--skills DIR] [--suite DIR] [--model qwen4-35b] [--effort high]
#           [--timeout-multiplier 1.0]
#
# Skills: the skill directories under --skills DIR (an explored variant, LAB/variants/<arm>), else the arm's entry in
# ops/skilllab/arms.json; NAME+forced also tells the agent to read them first.
# Task by task: each task takes its own GPU lease, so the class follows the clock (factory class in the night window
# SKILLS_NIGHT, default 00-08 Europe/Vilnius, owner's choice 2026-12-14; batch otherwise; SKILLS_CLASS forces one), and
# an interrupted cell resumes: tasks with OUT/done/<task> are skipped, an unfinished task is run again from scratch.
set -u
CODE=$(cd "$(dirname "$0")/../.." && pwd -P)
LAB=${SKILLS_LAB:-$HOME/skills-lab}
# model: qwen4-35b-nvfp4 is qwen4 in vLLM (ops/models/vllm_serve.sh, since 2026-12-15); qwen4-35b was the llama.cpp
# router's GGUF build (UD-Q4_K_XL), a different quantization, so its results stay apart under its own name.
arm= tasks= out= k=3 suite=$LAB/suites/skill2env-lite-net model=qwen4-35b-nvfp4 effort=high
# Pi gets the model's whole context as its window and as the cap of one reply (llama.cpp: one slot, n_ctx 262144, no
# n_predict cap). With Pi's default 16384-token reply cap 1 run in 6 ended mid-thought with nothing written (2026-12-15);
# its window was 131072, half the model's. Pi is pinned: Harbor installs @latest per trial otherwise.
ctx=${SKILLS_CONTEXT:-262144} piv=${SKILLS_PI_VERSION:-1.10.0} tmul=1.0 skilldir=
# Pi prepared once (pi_cache.sh) and mounted read-only into each fresh trial container (pi_agent.CachedPi links it
# instead of downloading nvm, Node and Pi: ~25 s a run). Missing copy: Harbor's own install, as before.
picache=$LAB/agent-cache/pi-$piv agent=pi mounts='[]'
if [ -s "$picache/VERSION" ]; then
  agent=ops.skilllab.pi_agent:CachedPi
  mounts=$(printf '[{"type":"bind","source":"%s","target":"/opt/skilllab-pi","read_only":true}]' "$picache")
fi
while [ $# -gt 0 ]; do
  case $1 in
    --arm) arm=$2 ;; --tasks) tasks=$2 ;; --out) out=$2 ;; --k) k=$2 ;; --suite) suite=$2 ;; --skills) skilldir=$2 ;;
    --model) model=$2 ;; --effort) effort=$2 ;; --timeout-multiplier) tmul=$2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
  shift 2
done
check_hold() {
  if [[ -e "$LAB/STOP" || ( -n "$out" && -e "$out/STOP" ) ]]; then
    echo "benchmark paused" >&2
    exit 130
  fi
}
export -f check_hold
check_hold
[ -n "$arm" ] && [ -s "$tasks" ] && [ -n "$out" ] || { echo "need --arm, --tasks FILE and --out" >&2; exit 2; }
base=${arm%+forced}
if [ -n "$skilldir" ]; then
  dirs=$(for d in "$skilldir"/*/; do [ -f "$d/SKILL.md" ] && echo "${d%/}"; done)
  [ -n "$dirs" ] || { echo "no skill under $skilldir" >&2; exit 2; }
else
  dirs=$(python3 "$CODE/ops/skilllab/components.py" "$base") || { echo "unknown arm $base" >&2; exit 2; }
  dirs=$(for d in $dirs; do echo "$CODE/ops/$d"; done)
fi
skills=()
for d in $dirs; do
  [ -f "$d/SKILL.md" ] || { echo "no SKILL.md in $d" >&2; exit 2; }
  skills+=(--skill "$d")
done
extra=()
[ "$arm" != "$base" ] && extra=(--extra-instruction "Before you start, read every skill offered to you and follow the ones that apply to this task.")
mkdir -p "$out/done" "$LAB/state"; chmod 700 "$LAB/state"
[ -s "$LAB/state/client-key" ] || (umask 077; head -c 24 /dev/urandom | base64 | tr -d '/+=' > "$LAB/state/client-key")
# Fingerprint new cells before work and at completion. Legacy resumes stay explicitly unverified.
check_inputs() {
  python3 "$CODE/ops/skilllab/evidence.py" "$out" "$tasks" "$suite" "$model" "$effort" "$ctx" "$piv" "$tmul" "$k" "$(readlink -f "$CODE")" "$arm" $dirs
}
if [ -f "$out/inputs.json" ] || [ ! -s "$out/cell.json" ]; then check_inputs || exit 1; fi
port=${SKILLS_RELAY_PORT:-18100}
[ -s "$out/cell.json" ] || printf '{"arm":"%s","skills":"%s","tasks":"%s","k":%s,"model":"%s","effort":"%s","code":"%s","started":"%s"}\n' \
  "$arm" "$(echo $dirs | sed "s#$HOME/##g")" "$tasks" "$k" "$model" "$effort" "$(basename "$(readlink -f "$CODE")")" "$(date -Is)" > "$out/cell.json"

lease_class() {  # factory class inside the night window, batch outside it
  [ -n "${SKILLS_CLASS:-}" ] && { echo "$SKILLS_CLASS"; return; }
  local window=${SKILLS_NIGHT:-00-08} hour
  hour=$((10#$(TZ=${SKILLS_TZ:-Europe/Vilnius} date +%H)))
  if [ "$hour" -ge $((10#${window%-*})) ] && [ "$hour" -lt $((10#${window#*-})) ]; then echo factory; else echo batch; fi
}

stop_relay() {
  local pid=$1 i
  kill -TERM "$pid" 2>/dev/null || return 0
  for ((i=0; i<20; i++)); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.1
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "relay $pid ignored TERM after Harbor exited, escalating" >> "$out/relay.log"
    kill -KILL "$pid" 2>/dev/null || :
  fi
  wait "$pid" 2>/dev/null || :
}
export -f stop_relay

inner() {
  check_hold
  if [[ $(curl -sS --max-time 5 -o /dev/null -w "%{http_code}" http://127.0.0.1:18000/health) != 200 ]]; then
    echo "Local inference unavailable before $TASK, keeping the cell paused" >> "$out/harbor.log"
    return 76
  fi
  export SKILLS_KEY; SKILLS_KEY=$(cat "$LAB/state/client-key")
  # The previous task's relay can still be stopping (it notices its parent is gone within 5 s): wait for a free port.
  # Without this the new relay failed to bind, the old one answered the check below and then exited, and the whole
  # task ran without a model and scored 0 (2026-12-14: 13 of 110 runs).
  for _ in $(seq 30); do curl -s -o /dev/null --max-time 2 "http://172.17.0.1:$port/" || break; sleep 1; done
  python3 "$CODE/ops/gpu/relay.py" --listen "172.17.0.1:$port" --client-key-file "$LAB/state/client-key" \
    --log "$out/calls.jsonl" >> "$out/relay.log" 2>&1 &
  local relay=$!
  # EXIT runs after inner returns. Capture the numeric PID while the local is in scope.
  trap "stop_relay $relay" EXIT
  for _ in $(seq 10); do curl -s -o /dev/null --max-time 2 "http://172.17.0.1:$port/" && break; sleep 1; done
  sleep 1
  # our own relay must be the one answering: a leftover one on the port would take the calls (2026-12-14)
  kill -0 "$relay" 2>/dev/null || { echo "relay did not start (port $port taken?), see relay.log" >> "$out/harbor.log"; return 70; }
  # Harbor builds the environment first. The relay reacquires at its first local call.
  if [[ -n ${GPU_LEASE_ID:-} ]]; then
    "${GPU_LEASE_BIN:-$HOME/.local/bin/gpu-lease}" checkpoint --no-wait || return 75
  fi
  # The task's runs go in parallel, as many as concurrency.py says from the model server's load during the last task
  # (more while the GPU sat idle during tool runs, fewer when requests queued for a slot); it samples while Harbor runs.
  local par watcher
  par=$(python3 "$CODE/ops/skilllab/concurrency.py" next "$out" --k "$k" 2>/dev/null || echo 1)
  python3 "$CODE/ops/skilllab/concurrency.py" watch "$out" --model "$model" 2>/dev/null &
  watcher=$!
  echo "harbor $TASK parallel $par" >> "$out/harbor.log"
  PYTHONPATH=$CODE PATH=$HOME/.local/bin:$PATH harbor run -p "$suite" -i "$TASK" -n "$par" -k "$k" -a "$agent" --mounts "$mounts" -m "openai/$model" \
    --base-url "http://172.17.0.1:$port/v1" --api-key-name SKILLS_KEY --ak model_api=openai-completions \
    --ak context_window="$ctx" --ak max_output_tokens="$ctx" --ak version="$piv" --effort "$effort" --timeout-multiplier "$tmul" \
    "${skills[@]}" "${extra[@]}" -o "$out/jobs/$TASK" >> "$out/harbor.log" 2>&1
  local rc=$?
  kill "$watcher" 2>/dev/null; wait "$watcher" 2>/dev/null
  echo "harbor $TASK exit $rc; next parallel $(python3 "$CODE/ops/skilllab/concurrency.py" decide "$out" --k "$k" 2>/dev/null)" >> "$out/harbor.log"
  if [ "$rc" = 0 ]; then  # a run that never got a model answer is no measurement: run the task again
    local dead
    dead=$(for r in "$out/jobs/$TASK"/*/*/result.json; do
      [ -e "$(dirname "$r")/trial.log" ] && jq -r '.agent_result.n_input_tokens // 0' "$r"; done | grep -cx 0)
    if [ "${dead:-0}" -gt 0 ]; then
      echo "$TASK: $dead runs got no model answer; the task runs again" >> "$out/harbor.log"; rc=75
      # the third void attempt of a task means the setup is broken, not unlucky: raise a health alert (view, phone)
      mkdir -p "$out/void"; echo "$(date -Is)" >> "$out/void/$TASK"
      if [ "$(wc -l < "$out/void/$TASK")" -ge 3 ]; then
        mkdir -p "$LAB/state"
        echo "$(date -Is) $(basename "$out") $TASK: 3 attempts without a model answer; runs paused 1 h, see $out/relay.log" > "$LAB/state/health-alert"
        rc=76
      fi
    elif [ "$(python3 "$CODE/ops/skilllab/lab.py" rows "$out/jobs/$TASK" --arm "$arm" --calls "$out/calls.jsonl" |
             jq -s '[.[] | select(.exception == "timed out waiting for the GPU")] | length')" -gt 0 ]; then
      # a run that timed out while other GPU work went first measured the queue, not the skill: run the task again,
      # up to 3 times (no health alert: the setup works); after that its runs stay out of the comparison
      mkdir -p "$out/gpuwait"; echo "$(date -Is)" >> "$out/gpuwait/$TASK"
      if [ "$(wc -l < "$out/gpuwait/$TASK")" -le 3 ]; then
        echo "$TASK: a run timed out waiting for the GPU; the task runs again" >> "$out/harbor.log"; rc=75
      else
        echo "$TASK: runs timed out waiting for the GPU 4 times; kept, those runs are left out" >> "$out/harbor.log"
      fi
    fi
  fi
  return $rc
}
export -f inner; export CODE LAB out port model effort k suite tmul arm ctx piv agent mounts
# arrays do not cross `bash -c`: pass them as newline lists and rebuild them there
export SKILLS EXTRA; SKILLS=$(printf '%s\n' "${skills[@]}"); EXTRA=$(printf '%s\n' "${extra[@]}")
export GPU_LEASE_BIN=${GPU_LEASE_BIN:-$HOME/.local/bin/gpu-lease}
rc=0
while read -r TASK; do
  [ -n "$TASK" ] || continue
  [[ "$TASK" != */* && "$TASK" != . && "$TASK" != .. ]] || exit 64
  [ -e "$out/done/$TASK" ] && continue
  check_hold
  # Keep interrupted evidence outside the active jobs tree used by the row reader.
  if [[ -e "$out/jobs/$TASK" ]]; then
    previous=$(mktemp -d "$out/interrupted.XXXXXXXX") || exit 1
    mv -- "$out/jobs/$TASK" "$previous/" || exit 1
  fi
  export TASK
  if [ "${SKILLS_HOSTED:-0}" = 1 ]; then
    : "${SKILLS_GATEWAY_TOKEN:?scoped token required}"
    PYTHONPATH=$CODE PATH=$HOME/.local/bin:$PATH harbor run -p "$suite" -i "$TASK" -n 1 -k "$k" -a "$agent" --mounts "$mounts" -m "anthropic/$model" \
      --base-url "${SKILLS_GATEWAY:?gateway required}" --api-key-name SKILLS_GATEWAY_TOKEN \
      --ak model_api=anthropic-messages --ak context_window="$ctx" --ak max_output_tokens="$ctx" --ak version="$piv" --effort "$effort" --timeout-multiplier "$tmul" \
      "${skills[@]}" "${extra[@]}" -o "$out/jobs/$TASK" >> "$out/harbor.log" 2>&1 </dev/null
  else
    "$GPU_LEASE_BIN" run --name "skills:$arm" --class "$(lease_class)" -- bash -c \
      'mapfile -t skills < <(printf "%s" "$SKILLS" | grep .); mapfile -t extra < <(printf "%s" "$EXTRA" | grep .); inner' </dev/null
  fi
  rc=$?
  [ "$rc" = 0 ] || break
  touch "$out/done/$TASK"
  # Public suites pull a large base image per task (SWE-rebench: several GB) and Harbor removes only the image it
  # built: with the disk under SKILLS_KEEP_FREE_GB free, drop this task's base image (a later arm pulls it again).
  free=$(df --output=avail -BG "$HOME" | tail -1 | tr -dc 0-9)
  if [ "${free:-0}" -lt "${SKILLS_KEEP_FREE_GB:-200}" ]; then
    base=$(awk 'toupper($1) == "FROM" {print $2; exit}' "$suite/$TASK/environment/Dockerfile" 2>/dev/null)
    case "$base" in
      ""|mcr.microsoft.com/playwright*) ;;  # our build tasks share one base image: keep it
      *) docker rmi "$base" > /dev/null 2>&1 && echo "$TASK: removed base image $base (${free} GB free)" >> "$out/harbor.log"
         # Harbor builds the task image with BuildKit, which keeps its own copy of the base layers: rmi alone frees
         # nothing (measured 2026-12-14: ~2.5 GB kept per SWE task, 89 GB after one day). The default prune drops
         # only cache no image or running build uses, so the factory's image-service cache stays.
         docker builder prune -f > /dev/null 2>&1 ;;
    esac
  fi
  rm -f "$out/void/$TASK" "$LAB/state/health-alert"  # a task with model answers again: the setup works
done < "$tasks"
if [ -f "$out/inputs.json" ]; then check_inputs || exit 1; fi
python3 "$CODE/ops/skilllab/lab.py" rows "$out/jobs" --arm "$arm" --calls "$out/calls.jsonl" > "$out/rows.jsonl"
if [ "$rc" = 0 ]; then
  echo "cell $arm exit 0, $(wc -l < "$out/rows.jsonl") rows" | tee -a "$out/harbor.log"
else
  echo "stopped: cell $arm at $TASK (exit $rc); the next run resumes" | tee -a "$out/harbor.log"
fi
exit $rc
