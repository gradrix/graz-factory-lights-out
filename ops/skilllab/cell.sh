#!/usr/bin/env bash
# One skills-lab cell on the rig (unit 31): an arm (a skill directory, or none) on a fixed task list, every task run K
# times by the Pi agent through Harbor, one task at a time, the model reached only through the GPU relay inside a batch
# lease. Writes OUT/jobs (Harbor), OUT/calls.jsonl (relay), OUT/rows.jsonl (lab.py rows) and OUT/cell.json.
#
#   cell.sh --arm NAME --tasks FILE --out DIR [--k 3] [--suite DIR] [--model qwen4-35b] [--effort high]
#           [--timeout-multiplier 1.0]
#
# The arm's skill directories come from ops/skilllab/arms.json; NAME+forced also tells the agent to read them first.
# The task list holds task directory names of the local suite (lab.py pick). Code runs from this script's checkout.
set -u
CODE=$(cd "$(dirname "$0")/../.." && pwd)
LAB=${SKILLS_LAB:-$HOME/skills-lab}
arm= tasks= out= k=3 suite=$LAB/suites/skill2env-lite-net model=qwen4-35b effort=high tmul=1.0
while [ $# -gt 0 ]; do
  case $1 in
    --arm) arm=$2 ;; --tasks) tasks=$2 ;; --out) out=$2 ;; --k) k=$2 ;; --suite) suite=$2 ;;
    --model) model=$2 ;; --effort) effort=$2 ;; --timeout-multiplier) tmul=$2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
  shift 2
done
[ -n "$arm" ] && [ -s "$tasks" ] && [ -n "$out" ] || { echo "need --arm, --tasks FILE and --out" >&2; exit 2; }
base=${arm%+forced}
dirs=$(python3 -c 'import json,sys; a=json.load(open(sys.argv[1]))["arms"]; print("\n".join(a[sys.argv[2]]))' \
  "$CODE/ops/skilllab/arms.json" "$base") || { echo "unknown arm $base (ops/skilllab/arms.json)" >&2; exit 2; }
skills=()
for d in $dirs; do
  [ -f "$CODE/ops/$d/SKILL.md" ] || { echo "no SKILL.md in ops/$d" >&2; exit 2; }
  skills+=(--skill "$CODE/ops/$d")
done
extra=()
[ "$arm" != "$base" ] && extra=(--extra-instruction "Before you start, read every skill offered to you and follow the ones that apply to this task.")
mkdir -p "$out" "$LAB/state"; chmod 700 "$LAB/state"
[ -s "$LAB/state/client-key" ] || (umask 077; head -c 24 /dev/urandom | base64 | tr -d '/+=' > "$LAB/state/client-key")
port=${SKILLS_RELAY_PORT:-18100}
filters=(); while read -r name; do [ -n "$name" ] && filters+=(-i "$name"); done < "$tasks"
printf '{"arm":"%s","skills":"%s","tasks":"%s","k":%s,"model":"%s","effort":"%s","code":"%s","started":"%s"}\n' \
  "$arm" "$(echo $dirs)" "$tasks" "$k" "$model" "$effort" "$(basename "$(readlink -f "$CODE")")" "$(date -Is)" > "$out/cell.json"

inner() {
  export SKILLS_KEY; SKILLS_KEY=$(cat "$LAB/state/client-key")
  python3 "$CODE/ops/gpu/relay.py" --listen "172.17.0.1:$port" --client-key-file "$LAB/state/client-key" \
    --log "$out/calls.jsonl" >> "$out/relay.log" 2>&1 &
  local relay=$!; trap 'kill $relay 2>/dev/null' EXIT
  for _ in 1 2 3 4 5; do curl -s -o /dev/null "http://172.17.0.1:$port/" && break; sleep 1; done
  # our own relay must be the one answering: a leftover one on the port would take the calls (2026-12-14)
  kill -0 "$relay" 2>/dev/null || { echo "relay did not start (port $port taken?), see relay.log" >> "$out/harbor.log"; return 70; }
  PATH=$HOME/.local/bin:$PATH harbor run -p "$suite" "${filters[@]}" -n 1 -k "$k" -a pi -m "openai/$model" \
    --base-url "http://172.17.0.1:$port/v1" --api-key-name SKILLS_KEY --ak model_api=openai-completions \
    --ak context_window=131072 --effort "$effort" --timeout-multiplier "$tmul" \
    "${skills[@]}" "${extra[@]}" -o "$out/jobs" >> "$out/harbor.log" 2>&1
  echo "harbor exit $?" >> "$out/harbor.log"
}
export -f inner; export CODE LAB out port model effort k suite tmul
# arrays do not cross `bash -c`: pass them as NUL-free newline lists and rebuild them there
export FILTERS SKILLS EXTRA; FILTERS=$(printf '%s\n' "${filters[@]}"); SKILLS=$(printf '%s\n' "${skills[@]}")
EXTRA=$(printf '%s\n' "${extra[@]}")
GPU_LEASE_BIN=${GPU_LEASE_BIN:-$HOME/.local/bin/gpu-lease}
"$GPU_LEASE_BIN" run --name "skills:$arm" --class batch -- bash -c \
  'mapfile -t filters <<< "$FILTERS"; mapfile -t skills < <(printf "%s" "$SKILLS" | grep .); mapfile -t extra < <(printf "%s" "$EXTRA" | grep .); inner'
rc=$?
for job in "$out"/jobs/*/; do
  [ -d "$job" ] && python3 "$CODE/ops/skilllab/lab.py" rows "$job" --arm "$arm" --calls "$out/calls.jsonl"
done > "$out/rows.jsonl"
echo "cell $arm exit $rc, $(wc -l < "$out/rows.jsonl") rows" | tee -a "$out/harbor.log"
exit $rc
