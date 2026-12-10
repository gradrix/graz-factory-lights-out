# Helpers for rig queue jobs (ops/rig_queue.sh). A job sources this file from its pinned code snapshot:
#   CODE=~/gflo-mm/<rev>; source $CODE/ops/benchmark/queue_lib.sh
# GPU guard (from the unit 06 screen, 2026-12-09): the router once lost CUDA and models fell back to CPU silently, so
# before each model the router's CUDA is checked (restart once if lost), and after it the router log is searched for a
# CPU fallback; such a cell is marked INVALID_CPU and its rows are not used.
Q=${GFLO_QUEUE:-$HOME/rolebench/queue}

gpu_ok() { docker exec gflo-router nvidia-smi -L >/dev/null 2>&1; }

wait_yield() {  # a factory question is waiting (issue loop on acer): let it have the GPU between models
  local said=
  while [ -f "$Q/yield" ]; do
    [ -z "$said" ] && echo "$(date +%T) yielding to the issue loop" && said=1
    sleep 60
  done
}

# run_role OUT ROLE MODEL BASE_CONFIG [rolebench run args...]: one cell, guarded; prints "ROLE MODEL exit RC" and returns
# non-zero when the run failed or fell back to CPU (90: GPU lost for good). Loops count failures: `|| fails=$((fails+1))`.
run_role() {
  local out=$1 role=$2 model=$3 base=$4; shift 4
  local o=$out/$role/$model
  wait_yield
  [ -f "$o/INVALID_CPU" ] && rm -rf "$o"
  gpu_ok || { echo "$(date +%T) GPU lost in router, restarting"; docker restart gflo-router >/dev/null; sleep 15; }
  gpu_ok || { echo "$(date +%T) GPU still missing; stopping"; return 90; }
  local since; since=$(date +%s)
  mkdir -p "$o"
  (cd "$CODE" && GFLO_CODE=$(basename "$CODE") python3 ops/benchmark/rolebench.py run "$o" --bench ~/gflo-bench \
      --config "$base" --role "$role" --models "$model" --skills none "$@" >> "$o/run.log" 2>&1 &&
   python3 ops/benchmark/rolebench.py report "$o" >> "$o/run.log" 2>&1)
  local rc=$?
  if docker logs --since "$since" gflo-router 2>&1 | grep -q "no usable GPU found"; then
    touch "$o/INVALID_CPU"; echo "$role $model INVALID_CPU"; rc=91
  fi
  echo "$(date +%T) $role $model exit $rc"
  return $rc
}

# advance ROLE KEEP OUT [OUT...]: the models standings.py sends to the next stage, space separated.
advance() {
  local role=$1 keep=$2; shift 2
  (cd "$CODE" && python3 ops/benchmark/standings.py "$role" "$@" --keep "$keep" --json) | python3 -c \
    'import json,sys; print(" ".join(json.load(sys.stdin)["advance"]))'
}

# role_args ROLE: the item arguments of each role on the rig.
role_args() {
  case $1 in
    qa) echo "--qa-items $HOME/rolebench/qa-items-v2";;
    researcher) echo "--research-items $HOME/rolebench/research-items";;
    orchestrator) echo "--plan-items $HOME/rolebench/plan-items";;
    coder) echo "--items screen";;
  esac
}

# base_config NAME KEY=JSON...: writes $Q/configs/NAME.json from ~/rolebench/base.json with the given keys set.
base_config() {
  local name=$1; shift
  mkdir -p "$Q/configs"
  python3 - "$HOME/rolebench/base.json" "$Q/configs/$name.json" "$@" <<'EOF'
import json, sys
base = json.load(open(sys.argv[1]))
for pair in sys.argv[3:]:
    key, value = pair.split('=', 1)
    base[key] = json.loads(value)
json.dump(base, open(sys.argv[2], 'w'), indent=1)
EOF
  echo "$Q/configs/$name.json"
}

# reasoning MODEL: the registry's reasoning level for MODEL (what rolebench uses), from the pinned code.
reasoning() {
  python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["models"][sys.argv[2]].get("reasoning", "medium"))' \
    "$CODE/ops/models/registry.json" "$1"
}

# cell_ok OUT ROLE MODEL MIN: at least MIN rows scored in the cell (guards gates against runs that only erred).
cell_ok() {
  local f; f=$(ls $1/$2/$3/$2/$3/none/results.jsonl 2>/dev/null | head -1)
  [ -n "$f" ] || { echo "no results for $3"; return 1; }
  local n; n=$(python3 -c 'import json,sys; print(sum(1 for l in open(sys.argv[1]) if l.strip() and json.loads(l).get("scored", True)))' "$f")
  echo "$3: $n rows scored"; [ "$n" -ge "$4" ]
}
