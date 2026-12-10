# eta_min: 45
# Stage 1a follow-up (the plan's rule for a failed gate 110: look at grammar + thinking). Why do verdicts come back
# malformed? In job 110 about 60 of gpt-oss-20b's 70 answers stopped at the 4096-token limit. The reviewer's request on 8
# items, as it is and with one setting changed at a time (schema, low effort, 16K tokens), for the three screen models
# with the most malformed verdicts. Diagnosis only: sizes and finish reasons, nothing is adopted from it.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
wait_yield
gpu_ok || { docker restart gflo-router >/dev/null; sleep 15; gpu_ok || exit 90; }
OUT=~/rolebench/u25/s1-verdict-probe; mkdir -p $OUT
cd $CODE && python3 ops/benchmark/serve_probe.py verdicts ~/rolebench/qa-items-v2 $OUT/rows-$(date +%s).jsonl \
  gpt-oss-20b nemotron35-30b gemma4-26b
