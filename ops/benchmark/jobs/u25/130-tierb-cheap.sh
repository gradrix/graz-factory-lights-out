# eta_min: 420
# Stage 1c: tier B (experts in RAM) on the researcher and orchestrator roles, and reruns of incomplete screen cells.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-tierb
CFG=$HOME/rolebench/base.json
fails=0
for m in gpt-oss-120b qwen3-coder-next haru-122b; do
  for r in researcher orchestrator; do run_role $OUT $r $m $CFG $(role_args $r) || fails=$((fails+1)); done
done
# devstral orchestrator (19/30 scored) and gpt-oss-20b orchestrator (25/30): resume the screen cells in place, with the
# screen's code, because an OUT is bound to the code revision and registry entries it started with
NEW=$CODE; CODE=$HOME/gflo-mm/1479513
for m in devstral2-24b gpt-oss-20b; do run_role ~/rolebench/u06 orchestrator $m $CFG $(role_args orchestrator) || fails=$((fails+1)); done
CODE=$NEW
for r in researcher orchestrator; do (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u06 $OUT); done
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
