"""Unit 19 comparison: does expanding a wish help the coder? Raw wish vs expanded spec, same coder, hidden judges.

  compare.py WISHES.json JUDGES OUT --expander CONFIG --coder CONFIG [--arms raw,expanded] [--rounds 3]

WISHES.json: {"NAME": "wish text", ...}. JUDGES/NAME holds that wish's judge tests (pytest-playwright, elements by
role and text, written independently of both arms). Per wish and arm: expand.py (raw or expanded), factory.py
--stage-only (the arm's own tests gate staging; failures become repair rounds), then the judge on the staged release.
Nothing is deployed. One JSON line per cell in OUT/results.jsonl; rerunning skips finished cells.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import expand  # noqa: E402
import ship  # noqa: E402


ARMS = {'raw': ['--raw'], 'expanded': [],  # waydriver: the same expander with the SFLO Waydriver skill appended (user question, unit 19)
        'waydriver': ['--skill', str(HERE.parents[1] / 'ops' / 'skills' / 'sflo' / 'sflo-waydriver' / 'SKILL.md')]}


def cell(name, wish, arm, judges, out, expander, coder, rounds, remote):
    work = out / name / arm
    started = time.time()
    row = {'wish': name, 'arm': arm}
    step = subprocess.run([sys.executable, str(HERE / 'expand.py'), name, wish, str(work), '--config', str(expander)]
                          + ARMS[arm], capture_output=True, text=True)
    row['expand_s'] = round(time.time() - started)
    if step.returncode:
        return dict(row, result='expand_refused', detail=(step.stdout + step.stderr)[-600:])
    built = subprocess.run([sys.executable, str(HERE / 'factory.py'), f'cmp-{name}', str(work / 'task'), str(work / 'tests'),
                            '--config', str(coder), '--rounds', str(rounds), '--stage-only'], capture_output=True, text=True)
    log = work / 'task' / 'rounds.jsonl'
    row['rounds'] = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    row['build_s'] = round(time.time() - started) - row['expand_s']
    if built.returncode or not (work / 'task' / 'release' / 'index.html').exists():
        return dict(row, result='not_built', judge_passed=0, judge_failed=None)
    votes = []  # browser judges are not perfectly stable (a dodging button can land where it was): best of three
    for _ in range(3):
        ok, output = remote.stage(work / 'task' / 'release', judges / name)
        votes.append((ok,) + expand.outcome(output))
    ok = sum(v[0] for v in votes) >= 2
    return dict(row, result='judge_pass' if ok else 'judge_fail', judge_votes=[v[0] for v in votes],
                judge_passed=votes[-1][2], judge_failed=votes[-1][1])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('wishes')
    parser.add_argument('judges')
    parser.add_argument('out')
    parser.add_argument('--expander', required=True)
    parser.add_argument('--coder', required=True)
    parser.add_argument('--arms', default='raw,expanded')
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = out / 'results.jsonl'
    done = {(r['wish'], r['arm']) for r in map(json.loads, results.read_text().splitlines())} if results.exists() else set()
    remote = ship.DockerRemote()
    for name, wish in json.loads(Path(args.wishes).read_text()).items():
        for arm in args.arms.split(','):
            if (name, arm) in done:
                continue
            row = cell(name, wish, arm, Path(args.judges), out, Path(args.expander), Path(args.coder), args.rounds, remote)
            with results.open('a') as stream:
                stream.write(json.dumps(row) + '\n')
            print(json.dumps({k: v for k, v in row.items() if k != 'rounds'}), flush=True)


if __name__ == '__main__':
    main()
