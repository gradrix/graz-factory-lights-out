# eta_min: 330
# Stage 4a (pulled forward, 2026-12-10): the decision the role benchmark exists for, measured on the factory's real
# pipeline. The best coder with the best QA model of another family as its reviewer (config review_model), on the
# screen's coder tasks and the features gate, against the same coder reviewing itself (the screen's coder cell and job
# 140's features run). Outcome per task: delivered and correct, false accepts. Adopt the mix only if it is not worse on
# delivered-and-correct (paired interval) and has fewer false accepts. Only the reviewer differs: verdict format stays as
# in the baseline (no constrained output), whatever job 110 decided.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
family() { echo "${1%-abl}" | sed 's/-unc$//'; }
if ls $Q/done/110-*.sh >/dev/null 2>&1; then QA_OUTS=$HOME/rolebench/u25/s1-constrained; QA_KEYS='constrained=true'
else QA_OUTS="$HOME/rolebench/u06 $HOME/rolebench/u25/s1-qa-fit"; QA_KEYS='constrained=false'; fi
coder=$(advance coder 1 ~/rolebench/u06 | cut -d' ' -f1)
reviewer=$(for m in $(advance qa 6 $QA_OUTS); do [ "$(family $m)" != "$(family $coder)" ] && echo $m; done | head -1)
[ -n "$coder" ] && [ -n "$reviewer" ] || { echo "no coder ($coder) or reviewer ($reviewer)"; exit 1; }
echo "coder $coder, reviewer $reviewer"
CFG=$(base_config mix "review_model=\"$reviewer\"" "review_reasoning=\"$(reasoning $reviewer)\"")
fails=0
run_role ~/rolebench/u25/s4-mix coder $coder $CFG --items screen || fails=$((fails+1))
(cd $CODE && python3 ops/benchmark/standings.py coder ~/rolebench/u06 ~/rolebench/u25/s4-mix --against $coder ~/rolebench/u06)
GCFG=$(base_config gate-mix "model=\"$coder\"" "reasoning=\"$(reasoning $coder)\"" "review_model=\"$reviewer\"" "review_reasoning=\"$(reasoning $reviewer)\"")
OUT=~/gflo-bench/runs/u25-features-mix-$coder; mkdir -p $OUT
wait_yield
(cd $CODE && GFLO_CODE=$(basename $CODE) python3 ops/benchmark/gate.py run ~/gflo-bench $OUT --config $GCFG --suites features >> $OUT/gate.log 2>&1) || fails=$((fails+1))
echo "--- mix"; head -30 $OUT/report.md 2>/dev/null
echo "--- self-review (job 140)"; head -30 ~/gflo-bench/runs/u25-features-$coder/report.md 2>/dev/null
[ $fails -eq 0 ] || { echo "$fails runs failed"; exit 1; }
