# eta_min: 40
# Stage 0c: rows the GPU loss of 2026-12-10 10:14 may have caused (unit 25 dig-deeper: a rig deploy's systemctl
# daemon-reload cut the router off the GPU). inkling2-mini's coder task 57271fe ended "interrupted" at that moment and
# edc7d71 ran just after it; both rows are set aside (kept in suspect-rows.jsonl) and asked again with the screen's own
# code, so the cell stays comparable with the rest of the screen.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
ls $Q/done/100-*.sh >/dev/null 2>&1 || { echo "screen not finished"; exit 1; }
CELL=~/rolebench/u06/coder/inkling2-mini/coder/inkling2-mini/none
[ -f $CELL/suspect-rows.jsonl ] || {
  python3 - $CELL <<'PY'
import json, sys
from pathlib import Path
cell = Path(sys.argv[1]); rows = [json.loads(l) for l in (cell / 'results.jsonl').read_text().splitlines() if l.strip()]
suspect = {'57271fe', 'edc7d71'}
(cell / 'suspect-rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows if r['commit'] in suspect))
(cell / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows if r['commit'] not in suspect))
print('set aside', sum(r['commit'] in suspect for r in rows), 'rows')
PY
}
NEW=$CODE; CODE=$HOME/gflo-mm/1479513
run_role ~/rolebench/u06 coder inkling2-mini $HOME/rolebench/base.json $(role_args coder); rc=$?
CODE=$NEW
python3 -c 'import json,sys; [print(r["commit"], r["factory_status"], r["hidden_pass"]) for r in map(json.loads, open(sys.argv[1]))]' $CELL/results.jsonl
exit $rc
