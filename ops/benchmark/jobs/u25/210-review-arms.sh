# eta_min: 420
# Which reviewer lets the local coder deliver features (unit 30, 2026-12-13: is local enough, or does a frontier role
# pay for itself?). The features gate (6 mined features, hidden tests), qwen4-35b as the coder in every arm, two repeats
# per arm, arms alternating so a drift of the rig hits all of them:
#   hybrid: Codex gpt-6.1-sol (medium) reviews (hosted role slot, decision 006);
#   skill:  flash-next-coder reviews with the trace-inputs micro-skill (unit 20's provisional QA winner);
#   mix:    flash-next-coder reviews (the control: job 146's mix arm, rerun on the same code and night).
# Hosted: the run login staged from acer at $Q/hosted-auth.json (ops/controller/hosted_auth.sh) and a request budget per
# run (at most 150 Codex calls). The private features may go to the hosted model (owner, 2026-12-10); secrets never.
# Rule: gate_repeats.py, each new arm against mix (adopt only with at least as many delivered and fewer false accepts;
# incomplete data fails). A hybrid run that made no Codex call measured nothing hosted: the job fails.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
coder=qwen4-35b; reviewer=flash-next-coder; hosted=codex:gpt-6.1-sol
level=$(reasoning $coder); rlevel=$(reasoning $reviewer)
AUTH=${GFLO_HOSTED_AUTH_FILE:-$Q/hosted-auth.json}
[ -s "$AUTH" ] || { echo "no staged hosted login at $AUTH (run hosted_auth.sh from acer)"; exit 1; }
export GFLO_CODEX_AUTH=$AUTH PATH=$HOME/.local/share/gflo/codex/0.177.3/bin:$PATH
RUNS=${GFLO_RUNS:-$HOME/gflo-bench/runs/u30-review-arms}
fails=0; mix=; skill=; hybrid=
for k in 1 2; do
  for arm in hybrid skill mix; do
    OUT=$RUNS/$arm-$k; mkdir -p $OUT
    case $arm in
      hybrid) cfg=$(base_config ra-hybrid-$k "model=\"$coder\"" "reasoning=\"$level\"" "review_model=\"$hosted\"" \
                "review_reasoning=\"medium\"" "mode=\"hybrid\"" "budget_file=\"$OUT/budget.json\"" \
                'request_budget={"max_calls": 150, "seconds": 86400}') ;;
      skill) cfg=$(base_config ra-skill "model=\"$coder\"" "reasoning=\"$level\"" "review_model=\"$reviewer\"" \
               "review_reasoning=\"$rlevel\"" "review_skill_file=\"$CODE/ops/skills/micro/qa/trace-inputs.md\"") ;;
      mix) cfg=$(base_config ra-mix "model=\"$coder\"" "reasoning=\"$level\"" "review_model=\"$reviewer\"" \
             "review_reasoning=\"$rlevel\"") ;;
    esac
    wait_yield
    gpu_ok || { echo "$(date +%T) GPU lost in router, restarting"; docker restart gflo-router >/dev/null; sleep 15; }
    gpu_ok || { echo "$(date +%T) GPU still missing; stopping"; exit 90; }
    since=$(date +%s)
    (cd $CODE && GFLO_CODE=$(basename $CODE) python3 ops/benchmark/gate.py run ~/gflo-bench $OUT --config $cfg --suites features >> $OUT/gate.log 2>&1)
    rc=$?
    if docker logs --since "$since" gflo-router 2>&1 | grep -q "no usable GPU found"; then touch $OUT/INVALID_CPU; rc=91; fi
    if [ $arm = hybrid ] && [ $rc -eq 0 ]; then
      calls=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sum(str(c.get("model","")).startswith("codex:") for c in d.get("calls",[])))' "$OUT/budget.json" 2>/dev/null || echo 0)
      echo "$(date +%T) hybrid $k: $calls Codex calls"
      [ "${calls:-0}" -gt 0 ] || { echo "hybrid $k made no Codex call: nothing hosted was measured"; rc=92; }
    fi
    echo "$(date +%T) $arm $k exit $rc"; [ $rc -eq 0 ] || fails=$((fails+1))
    eval "$arm=\"\$$arm $OUT\""
  done
done
[ $fails -eq 0 ] || { echo "$fails runs failed"; exit 1; }
verdict=0
for arm in hybrid skill; do
  echo "--- $arm against mix"
  eval "outs=\$$arm"
  (cd $CODE && python3 ops/benchmark/gate_repeats.py --base $mix --new $outs --of 6) || verdict=1
done
exit $verdict
