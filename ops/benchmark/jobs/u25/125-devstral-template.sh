# eta_min: 70
# Stage 1c': devstral with the relaxed chat template (registry chat_template; the GGUF one refused a user turn after tool
# results, so 11 of 30 screen orchestrator requests failed). Reruns the multi-turn roles in a new OUT; standings over
# u06 + this OUT use these rows for devstral (settings-aware repeats: the registry entry differs). Fails if any request
# still fails on the template.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
OUT=~/rolebench/u25/s1-devstral; fails=0
for r in orchestrator researcher; do run_role $OUT $r devstral2-24b $HOME/rolebench/base.json $(role_args $r) || fails=$((fails+1)); done
bad=$(cat $OUT/*/devstral2-24b/*/devstral2-24b/none/results.jsonl 2>/dev/null | grep -c "While executing")
echo "template errors: $bad"
for r in orchestrator researcher; do (cd $CODE && python3 ops/benchmark/standings.py $r ~/rolebench/u06 $OUT); done
[ "$bad" -eq 0 ] || { echo "the template still fails"; exit 1; }
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
