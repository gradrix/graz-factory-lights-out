# Stage 1a: does a schema-held verdict (json_schema grammar) work with thinking on this router? Probe on the model with the
# most malformed verdicts (gpt-oss-20b, 61/70) and on the QA leader (qwen4-35b, 1/70). Gate: gpt-oss malformed <= 10 and
# qwen4 balanced not lower than its greedy screen score by more than 0.05; otherwise stage 1b does not run.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-constrained
CFG=$(base_config constrained 'constrained=true')
for m in gpt-oss-20b qwen4-35b; do run_role $OUT qa $m $CFG $(role_args qa) || exit 1; done
mal=$(cat $OUT/qa/gpt-oss-20b/qa/gpt-oss-20b/none/results.jsonl | python3 -c 'import sys,json; print(sum(json.loads(l).get("malformed",False) for l in sys.stdin))')
new=$(cd $CODE && python3 ops/benchmark/standings.py qa $OUT --json | python3 -c 'import sys,json; print({r["model"]:r["score"] for r in json.load(sys.stdin)["models"]}.get("qwen4-35b",0))')
echo "gpt-oss-20b malformed $mal; qwen4-35b constrained $new (greedy screen 0.858)"
[ "$mal" -le 10 ] && python3 -c "import sys; sys.exit(0 if $new >= 0.808 else 1)" || { echo "GATE FAIL: constrained output not adopted"; exit 1; }
echo "GATE PASS"
