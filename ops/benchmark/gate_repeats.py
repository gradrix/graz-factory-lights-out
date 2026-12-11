"""Compare two arms of the model gate's features suite over repeats (unit 25, job 146).

    gate_repeats.py --base OUT [OUT ...] --new OUT [OUT ...] --of N

Each OUT is one `gate.py run` directory (features/results.jsonl); several OUTs of an arm are repeats. One run per arm
cannot compare arms: the same coder on the same task, at temperature 0, gives another patch each time (jobs 140 and
145, 2026-12-11). Per task the score is the share of repeats delivered and correct; the difference new minus base is
paired by task, with a 90% bootstrap interval over tasks (it does not cover the spread between repeats).

Adopt the new arm only if it delivers at least as much (mean difference >= 0) and has fewer false accepts; a tie keeps
the base. Missing data fails closed: every OUT needs N scored tasks, the same tasks, and both arms as many OUTs, or the
verdict is `incomplete` and the exit code 1.
"""
import argparse
import json
from pathlib import Path
import random
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate import rows  # noqa: E402


def load(outs):
    return [{row['commit']: row for row in rows(Path(out) / 'features' / 'results.jsonl')} for out in outs]


def delivered(row):
    return bool(row.get('delivered')) and bool(row.get('hidden_pass')) and not row.get('false_accept')


def problems(base, new, of):
    found = []
    if not base or len(base) != len(new):
        found.append(f'{len(base)} base runs against {len(new)} new runs')
    tasks = {frozenset(run) for run in base + new}
    if len(tasks) > 1:
        found.append('the runs hold different tasks')
    for arm, runs in (('base', base), ('new', new)):
        for k, run in enumerate(runs, 1):
            scored = sum(row.get('scored') is True for row in run.values())
            if scored != of or len(run) != of:
                found.append(f'{arm} run {k}: {scored} of {of} tasks scored')
    return found


def compare(base_outs, new_outs, of, draws=2000, seed=0):
    base, new = load(base_outs), load(new_outs)
    arms = {name: {'delivered': [sum(map(delivered, run.values())) for run in runs],
                   'false_accepts': [sum(bool(row.get('false_accept')) for row in run.values()) for run in runs]}
            for name, runs in (('base', base), ('new', new))}
    found = problems(base, new, of)
    if found:
        return {'verdict': 'incomplete', 'problems': found, 'arms': arms}
    tasks = sorted(base[0])
    rate = {name: {t: statistics.mean(delivered(run[t]) for run in runs) for t in tasks} for name, runs in (('base', base), ('new', new))}
    diff = [rate['new'][t] - rate['base'][t] for t in tasks]
    rng = random.Random(seed)
    boots = sorted(statistics.mean(rng.choice(diff) for _ in diff) for _ in range(draws))
    fewer = sum(arms['new']['false_accepts']) < sum(arms['base']['false_accepts'])
    return {'verdict': 'adopt' if statistics.mean(diff) >= 0 and fewer else 'keep base', 'arms': arms,
            'diff': round(statistics.mean(diff), 3),
            'interval': [round(boots[int(0.05 * (draws - 1))], 3), round(boots[int(0.95 * (draws - 1))], 3)],
            'tasks': {t: {'base': round(rate['base'][t], 2), 'new': round(rate['new'][t], 2)} for t in tasks}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--base', nargs='+', required=True)
    parser.add_argument('--new', nargs='+', required=True)
    parser.add_argument('--of', type=int, required=True, help='tasks every run must have scored')
    args = parser.parse_args()
    result = compare(args.base, args.new, args.of)
    print(json.dumps(result, indent=1))
    sys.exit(1 if result['verdict'] == 'incomplete' else 0)


if __name__ == '__main__':
    main()
