# eta_min: 40
# Stage 1a: does a schema-held verdict (json_schema grammar) work with thinking on this router? Probe on the model with the
# most malformed verdicts (gpt-oss-20b, 61/70) and on the QA leader (qwen4-35b, 1/70). Gate: both cells have >= 63 of 70
# rows scored (errors and timeouts do not count as success), gpt-oss malformed <= 10, and qwen4 not shown worse than
# its own greedy screen cell (paired over the same items: 90% upper bound of constrained - greedy >= 0). A fixed
# threshold sat inside qwen4's own interval (unit 25 audit). Otherwise stage 1b does not run and QA stays on json_object.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-constrained
CFG=$(base_config constrained 'constrained=true')
for m in gpt-oss-20b qwen4-35b; do run_role $OUT qa $m $CFG $(role_args qa); done
cell_ok $OUT qa gpt-oss-20b 63 && cell_ok $OUT qa qwen4-35b 63 || { echo "GATE FAIL: too few scored rows"; exit 1; }
mal=$(python3 -c 'import json,sys; print(sum(json.loads(l).get("malformed", False) for l in open(sys.argv[1]) if l.strip()))' \
  $OUT/qa/gpt-oss-20b/qa/gpt-oss-20b/none/results.jsonl)
pair=$(cd $CODE && python3 ops/benchmark/standings.py qa $OUT --against qwen4-35b ~/rolebench/u06)
upper=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["interval"][1])' "$pair")
echo "gpt-oss-20b malformed $mal; qwen4-35b constrained vs greedy: $pair"
[ "$mal" -le 10 ] && python3 -c "import sys; sys.exit(0 if $upper >= 0 else 1)" || { echo "GATE FAIL: constrained output not adopted"; exit 1; }
echo "GATE PASS"
