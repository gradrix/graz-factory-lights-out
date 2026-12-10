# eta_min: 600
# Stage 2c: the harder items. (a) QA on real model patches labelled by hidden tests (job 107's harvest) for the QA
# leaders; (b) researcher on the harder kinds (two-hop callers, constant-resolved defaults, real vs made-up names with the
# same wording) for every model that advanced in another role, since the easy researcher items rank no one.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
fails=0
until [ -f $Q/harvest.done ] || [ -f $Q/harvest.failed ]; do sleep 120; done
if ls $Q/done/110-*.sh >/dev/null 2>&1; then QA_OUTS=$HOME/rolebench/u25/s1-constrained; QA_CFG=$Q/configs/constrained.json
else QA_OUTS="$HOME/rolebench/u06 $HOME/rolebench/u25/s1-qa-new"; QA_CFG=$HOME/rolebench/base.json; fi
if [ -f $Q/harvest.done ]; then
  cat ~/rolebench/qa-real/items/harvest.json
  for m in $(advance qa 4 $QA_OUTS); do run_role ~/rolebench/u25/s2c-qa-real qa $m $QA_CFG --qa-items ~/rolebench/qa-real/items || fails=$((fails+1)); done
  (cd $CODE && python3 ops/benchmark/standings.py qa ~/rolebench/u25/s2c-qa-real)
else echo "harvest failed: $Q/logs/harvest.log"; fails=$((fails+1)); fi
HARD=~/rolebench/research-items-hard
if [ ! -f $HARD/items.json ]; then
  snaps=$(python3 -c 'import json,sys; print(" ".join(f"{k}={v}" for k, v in json.load(open(sys.argv[1]))["snapshots"].items()))' ~/rolebench/research-items/items.json)
  (cd $CODE && python3 ops/benchmark/research.py build $HARD $snaps --hard --per-kind 8) || fails=$((fails+1))
fi
OTHERS="$HOME/rolebench/u06 $HOME/rolebench/u25/s1-tierb"
models=$( (advance qa 4 $QA_OUTS; advance orchestrator 4 $OTHERS; advance coder 4 $HOME/rolebench/u06) | tr ' ' '\n' | grep . | sort -u)
echo "researcher (hard) on: $models"
for m in $models; do run_role ~/rolebench/u25/s2c-research-hard researcher $m $HOME/rolebench/base.json --research-items $HARD || fails=$((fails+1)); done
(cd $CODE && python3 ops/benchmark/standings.py researcher ~/rolebench/u25/s2c-research-hard)
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
