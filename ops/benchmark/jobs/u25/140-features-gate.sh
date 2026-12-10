# eta_min: 240
# Stage 1d: the October blocker. The model gate's features suite (6 mined multi-commit features, hidden tests; October
# baseline 2/6 delivered with 3 false accepts, gate >= 4/6 with <= 1) on the two best coders of the screen, each at its
# registry reasoning level for work and review (as in the screen).
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
# Two different base models: an abliterated or uncensored variant is the same model for this question (unit 25 audit).
top=$(for m in $(advance coder 6 ~/rolebench/u06); do echo "${m%-abl}" | sed 's/-unc$//' | tr '\n' ' '; echo "$m"; done | awk '!seen[$1]++ {print $2}' | head -2 | tr '\n' ' ')
[ -n "$top" ] || { echo "no coder advanced"; exit 1; }
echo "coders: $top"
fails=0
for m in $top; do
  wait_yield
  level=$(reasoning $m)
  CFG=$(base_config gate-$m "model=\"$m\"" "reasoning=\"$level\"" "review_reasoning=\"$level\"")
  OUT=~/gflo-bench/runs/u25-features-$m
  mkdir -p $OUT
  (cd $CODE && GFLO_CODE=$(basename $CODE) python3 ops/benchmark/gate.py run ~/gflo-bench $OUT --config $CFG --suites features >> $OUT/gate.log 2>&1)
  rc=$?; echo "$m gate exit $rc"; [ $rc -eq 0 ] || fails=$((fails+1))
  cat $OUT/report.md 2>/dev/null | head -30
done
[ $fails -eq 0 ] || exit 1
