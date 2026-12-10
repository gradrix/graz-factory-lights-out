# Stage 1d: the October blocker. The model gate's features suite (6 mined multi-commit features, hidden tests; October
# baseline 2/6 delivered with 3 false accepts, gate >= 4/6 with <= 1) on the two best coders of the screen.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
top=$(advance coder 2 ~/rolebench/u06)
echo "coders: $top"
for m in $top; do
  wait_yield
  CFG=$(base_config gate-$m "model=\"$m\"")
  OUT=~/gflo-bench/runs/u25-features-$m
  mkdir -p $OUT
  (cd $CODE && GFLO_CODE=$(basename $CODE) python3 ops/benchmark/gate.py run ~/gflo-bench $OUT --config $CFG --suites features >> $OUT/gate.log 2>&1)
  echo "$m gate exit $?"; cat $OUT/report.md 2>/dev/null | head -30
done
