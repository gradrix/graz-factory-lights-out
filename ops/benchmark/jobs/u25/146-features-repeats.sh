# eta_min: 350
# The features gate (6 mined features, hidden tests), three repeats per arm: qwen4-35b reviewing itself against the same
# coder with flash-next-coder as its reviewer. Jobs 140 and 145 gave 5/6 and 2/6 from one run each, but the coder
# already differed before any review ran, so they compare nothing (steward, 2026-12-11). Arms alternate, so a drift of the rig hits
# both. Same pinned code and coder settings; the reviewer, at its registry level, is the only difference.
# Rule: gate_repeats.py (the mix only if it delivers at least as much with fewer false accepts; incomplete data fails).
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
coder=qwen4-35b; reviewer=flash-next-coder
level=$(reasoning $coder); rlevel=$(reasoning $reviewer)
SELF=$(base_config gate-repeat-self "model=\"$coder\"" "reasoning=\"$level\"" "review_reasoning=\"$level\"")
MIX=$(base_config gate-repeat-mix "model=\"$coder\"" "reasoning=\"$level\"" "review_model=\"$reviewer\"" "review_reasoning=\"$rlevel\"")
RUNS=~/gflo-bench/runs/u25-features-repeats
fails=0; self=; mix=
for k in 1 2 3; do
  for arm in self mix; do
    OUT=$RUNS/$arm-$k; mkdir -p $OUT
    wait_yield
    gpu_ok || { echo "$(date +%T) GPU lost in router, restarting"; docker restart gflo-router >/dev/null; sleep 15; }
    gpu_ok || { echo "$(date +%T) GPU still missing; stopping"; exit 90; }
    since=$(date +%s)
    cfg=$SELF; [ $arm = mix ] && cfg=$MIX
    (cd $CODE && GFLO_CODE=$(basename $CODE) python3 ops/benchmark/gate.py run ~/gflo-bench $OUT --config $cfg --suites features >> $OUT/gate.log 2>&1)
    rc=$?
    if docker logs --since "$since" gflo-router 2>&1 | grep -q "no usable GPU found"; then touch $OUT/INVALID_CPU; rc=91; fi
    echo "$(date +%T) $arm $k exit $rc"; [ $rc -eq 0 ] || fails=$((fails+1))
    [ $arm = self ] && self="$self $OUT" || mix="$mix $OUT"
  done
done
[ $fails -eq 0 ] || { echo "$fails runs failed"; exit 1; }
(cd $CODE && python3 ops/benchmark/gate_repeats.py --base $self --new $mix --of 6)
