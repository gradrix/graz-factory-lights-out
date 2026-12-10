# eta_min: 720
# Stage 2a: calibrate four public suites on the anchor model (qwen4-35b, the screen's best all-rounder) before spending
# GPU days on them. 6 fixed tasks each: featurebench-lite (feature-sized work, October's failure), swe-gen-js features
# (JS/TS), devopsgym (DevOps-flavoured code and test generation), slopcodebench (multi-checkpoint work: planning).
# Keep a suite for the model comparison only if the anchor's mean reward is in [0.1, 0.9] (it separates models) and
# under 25% of its trials failed in the harness; the kept list goes to $Q/s2-suites.txt with per-task minutes, and the
# agent sizes stage 2b from it.
CODE=__CODE__; source $CODE/ops/benchmark/queue_lib.sh
M=qwen4-35b
harbor_cell featurebench featurebench/featurebench-lite featurebench-lite $M u25-cal-featurebench 6
harbor_cell swe-gen-js abundant/swe-gen-js swe-gen-js $M u25-cal-swe-gen-js 6 feature
harbor_cell devopsgym MichaelY310/devopsgym devopsgym $M u25-cal-devopsgym 6
harbor_cell slopcodebench gabeorlanski/slopcodebench slopcodebench $M u25-cal-slopcodebench 6
: > $Q/s2-suites.txt
for s in featurebench swe-gen-js devopsgym slopcodebench; do
  python3 - $s ~/rolebench/u25/s2-public/$s/$M/none/results.jsonl ~/harbor/jobs/u25-cal-$s >> $Q/s2-suites.txt <<'PY'
import json, sys, glob, datetime
suite, rows_path, job = sys.argv[1:]
rows = [json.loads(l) for l in open(rows_path)]
scored = [r for r in rows if r['scored']]
mean = sum(r['reward'] for r in scored) / len(scored) if scored else 0
minutes = []
for p in glob.glob(job + '/*/result.json'):
    r = json.load(open(p))
    try:
        a, b = (datetime.datetime.fromisoformat(r[k].replace('Z', '+00:00')) for k in ('started_at', 'finished_at'))
        minutes.append((b - a).total_seconds() / 60)
    except Exception:
        pass
keep = 0.1 <= mean <= 0.9 and len(scored) >= 0.75 * len(rows)
print(f"{suite} {'keep' if keep else 'drop'} mean={mean:.2f} scored={len(scored)}/{len(rows)} "
      f"median_min={sorted(minutes)[len(minutes)//2] if minutes else 'na'}")
PY
done
cat $Q/s2-suites.txt
