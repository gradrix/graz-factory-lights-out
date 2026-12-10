# eta_min: 560
# Stage 1c: tier B (experts in RAM) and the October baseline on the researcher and orchestrator roles. The screen's
# devstral and gpt-oss orchestrator errors are model faults, now scored as wrong, so they are not rerun.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-tierb
CFG=$HOME/rolebench/base.json
fails=0
for m in $(registry_models B); do
  for r in researcher orchestrator; do run_role $OUT $r $m $CFG $(role_args $r) || fails=$((fails+1)); done
done
for r in researcher orchestrator; do (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u06 $OUT); done
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
