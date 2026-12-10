# Stage 1c: tier B (experts in RAM) on the researcher and orchestrator roles, and reruns of incomplete screen cells.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-tierb
CFG=$HOME/rolebench/base.json
for m in gpt-oss-120b qwen3-coder-next haru-122b; do
  for r in researcher orchestrator; do run_role $OUT $r $m $CFG $(role_args $r); done
done
# devstral orchestrator (19/30 scored) and gpt-oss-20b orchestrator (25/30): resume the screen cells in place
OLD=$CODE; CODE=$HOME/gflo-mm/1479513  # the screen's code: OUT is bound to it
for m in devstral2-24b gpt-oss-20b; do run_role ~/rolebench/u06 orchestrator $m $CFG $(role_args orchestrator); done
CODE=$OLD
for r in researcher orchestrator; do (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u06 $OUT); done
