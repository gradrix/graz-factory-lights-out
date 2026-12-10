# eta_min: 360
# Stage 1b: QA with constrained verdicts on every other model, tier B included (runs only if 1a passed).
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
ls $Q/done/110-*.sh >/dev/null 2>&1 || { echo "stage 1a did not pass"; exit 1; }
OUT=~/rolebench/u25/s1-constrained
CFG=$Q/configs/constrained.json
fails=0
for m in qwen4-35b-abl qwen38-27b qwen36-35b gemma4-26b inkling2-mini inkling2-mini-unc devstral2-24b nemotron35-30b seed-oss-36b gpt-oss-120b qwen3-coder-next haru-122b; do
  run_role $OUT qa $m $CFG $(role_args qa) || fails=$((fails+1))
done
(cd $CODE && python3 ops/benchmark/standings.py qa $OUT)
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
