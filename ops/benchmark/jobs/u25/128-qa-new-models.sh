# eta_min: 480
# Stage 1b (replaces job 120): QA for the models the screen never measured: seed-oss after its context fix and the tier B
# models that passed job 127's speed gate. Gate 110 failed, so with the screen's json_object verdicts. A new OUT, because
# s1-qa-new is bound to tier B's old serving arguments. Fails when the speed gate left no list, after seed-oss has run.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-qa-fit; CFG=$HOME/rolebench/base.json; fails=0
tierb=$(cat $Q/tierb-ok.txt 2>/dev/null)
[ -n "$tierb" ] || { echo "no tier B model passed job 127"; fails=1; }
echo "QA in $OUT: seed-oss-36b $tierb"
for m in seed-oss-36b $tierb; do run_role $OUT qa $m $CFG $(role_args qa) || fails=$((fails+1)); done
(cd $CODE && python3 ops/benchmark/standings.py qa ~/rolebench/u06 $OUT --keep 6)
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
