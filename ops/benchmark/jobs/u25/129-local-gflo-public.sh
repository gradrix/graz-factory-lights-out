# eta_min: 90
# Unit 25, external baseline (user, 2026-12-10): the screen's top coders on the 5 public gflo tasks, in the screen's
# setting (base config: greedy coder requests, so one run; repeats would repeat it), to compare with Codex CLI +
# gpt-6-luna on exactly those tasks (ops/benchmark/codex_arm.sh on acer, three repeats because a hosted model samples:
# ~/rolebench/u25/external-gpt-6-luna@medium/r1..r3). The comparison is printed at the end, and by:
#   standings.py coder ~/rolebench/u25/gflo-public ~/rolebench/u25/external-gpt-6-luna@medium/r* --items <the 5 commits> [--metric hidden]
# Two views: delivered (the factory accepted and the hidden tests pass; external rows have no reviewer, so this favours
# them) and hidden (the hidden tests alone, the like-for-like coding comparison).
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
models=$(advance coder 3 ~/rolebench/u06)
[ -n "$models" ] || { echo "coder: no leaders"; exit 1; }
echo "coder leaders: $models"
fails=0
for m in $models; do run_role ~/rolebench/u25/gflo-public coder $m ~/rolebench/base.json --items gflo-public || fails=$((fails+1)); done
items=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))["gflo-public"]["coder"]))' $CODE/ops/benchmark/rolebench.json)
ext=$(ls -d ~/rolebench/u25/external-*/r* 2>/dev/null || true)
for metric in delivered hidden; do
  echo "== $metric"; (cd $CODE && python3 ops/benchmark/standings.py coder ~/rolebench/u25/gflo-public $ext --items $items --metric $metric)
done
[ $fails -eq 0 ] || { echo "$fails cells failed"; exit 1; }
