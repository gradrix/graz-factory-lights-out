# eta_min: 560
# Stage 1c: tier B (experts in RAM) and the October baseline on the researcher and orchestrator roles. The screen's
# devstral and gpt-oss orchestrator errors are model faults, now scored as wrong, so they are not rerun.
# Only the models that passed the speed gate (job 127).
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-tierb
CFG=$HOME/rolebench/base.json
fails=0
tierb=$(cat $Q/tierb-ok.txt 2>/dev/null)
[ -n "$tierb" ] || { echo "no tier B model passed job 127"; exit 1; }
for m in $tierb; do
  for r in researcher orchestrator; do run_role $OUT $r $m $CFG $(role_args $r) || fails=$((fails+1)); done
done
for r in researcher orchestrator; do (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u06 $OUT); done
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
