# eta_min: 180
# Unit 26b, first live run of the request engine (ops/factory/engine.py) in local mode: qwen4-35b in every role
# (self-review, as unit 25's features gate leans), three small real requests against a snapshot of the public gflo
# repository (nothing private reaches a model or a log here). Evidence for unit 26: how often local mode delivers, and
# where it stalls (intent, plan, a step, final acceptance): that is where hybrid mode (26d) must help.
# Gate: the job fails only when the engine itself breaks (no record, or a crash); delivered/stopped/rejected are results.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
model=qwen4-35b; level=$(reasoning $model)
CFG=$(base_config engine-live "model=\"$model\"" "reasoning=\"$level\"")
RUNS=~/factory/engine-live/$(basename $CODE)
mkdir -p $RUNS
repo() {  # a fresh clean git repository of the pinned public code (the engine only reads it)
  local dir=$RUNS/repo-$1
  [ -d $dir/.git ] && return 0
  mkdir -p $dir && cp -a $CODE/. $dir/ && git -C $dir init -q -b main && git -C $dir add -A &&
    git -C $dir -c user.name=gflo -c user.email=gflo@local commit -qm "snapshot $(basename $CODE)"
}
cat > $RUNS/r1.txt <<'REQ'
Add a --version option to the gflo command line (python -m gflo --version) that prints the version from pyproject.toml and exits 0.
REQ
cat > $RUNS/r2.txt <<'REQ'
gpu-lease status (ops/gpu/lease.py) prints JSON. Add a --brief flag that prints one line instead: the holder's name (or "free") and how many requests wait, for example "queue:146 holds, 1 waiting".
REQ
cat > $RUNS/r3.txt <<'REQ'
ops/benchmark/standings.py: when a results file has no scored rows for a model, say so in one line naming the model instead of leaving it out silently.
REQ
broken=0
for n in 1 2 3; do
  wait_yield
  gpu_ok || { echo "$(date +%T) GPU lost in router, restarting"; docker restart gflo-router >/dev/null; sleep 15; }
  gpu_ok || { echo "$(date +%T) GPU still missing; stopping"; exit 90; }
  repo $n || { echo "request $n: snapshot failed"; broken=$((broken+1)); continue; }
  (cd $CODE && python3 ops/factory/engine.py run $RUNS/r$n.txt --repo $RUNS/repo-$n --out $RUNS/out-$n --config $CFG \
     --state $RUNS/state --environment-store ~/gflo-bench/envs > $RUNS/out-$n.log 2>&1)
  rc=$?
  status=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["status"])' $RUNS/out-$n/record.json 2>/dev/null || echo none)
  echo "$(date +%T) request $n: exit $rc, $status"
  case $status in delivered|stopped|rejected|"needs owner") ;; *) broken=$((broken+1));; esac
done
[ $broken -eq 0 ] || { echo "$broken requests broke the engine"; exit 1; }
