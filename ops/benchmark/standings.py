"""Role standings with uncertainty, and the mechanical cut to the next stage (unit 25, decision 017).

    standings.py ROLE OUT [OUT ...] [--keep N] [--json]

Each OUT is a rolebench output directory (one run; several OUTs of the same role are repeats). Every item gets one
score per model, the mean over repeats:

- coder: hidden tests pass (1/0);
- qa: verdict right (pass on a correct patch, repair on a defective one); a malformed verdict is wrong, because the
  factory cannot use it; the role score is the mean of the correct-patch and defective-patch rates (balanced);
- researcher: answer correct;
- orchestrator: file F2 of the plan against the real change (recall weighs twice precision: a missed file breaks the
  change, an extra one costs a read; no plan = 0). A localization proxy until plans are scored end to end.

Unscored rows (transport errors, timeouts) are left out. The interval is a 90% bootstrap over items (paired: the same
resampled items for every model). `advance` lists the models that go to the next stage: the leader, and every model whose
paired difference to the leader has an upper bound >= 0 (not shown to be worse), at most --keep of them by score. A model
with under 90% of the items scored is left out of the comparison and listed under `rerun`.
"""
import argparse
import json
import random
import statistics
from pathlib import Path

ROLES = ('coder', 'qa', 'researcher', 'orchestrator')


def item_score(role, row):
    if 'reward' in row:  # a public suite through Harbor (harbor_rows.py): the verifier's reward, 0..1
        return min(max(float(row['reward'] or 0.0), 0.0), 1.0)
    if role == 'coder':
        return float(bool(row.get('hidden_pass')))
    if role == 'qa':
        right = 'pass' if row.get('label') == 'correct' else 'repair'
        return float(not row.get('malformed') and row.get('decision') == right)
    if role == 'researcher':
        return float(bool(row.get('correct')))
    # File F2: recall weighs twice precision. A file the plan misses breaks the change; an extra file costs a read.
    # (F1 ranked qwen36-35b over qwen4-35b on precision alone, with equal recall: unit 25 note, 2026-12-10.)
    recall, precision = row.get('file_recall'), row.get('file_precision')
    if row.get('no_plan') or not recall or not precision:
        return 0.0
    return 5 * recall * precision / (4 * precision + recall)


def item_key(role, row):
    return row.get('commit') if role == 'coder' else row['id']


def collect(role, outs):
    """{model: {item: [scores over repeats]}} and {item: label} (QA only), from every OUT's cells of ROLE. A skill arm
    other than `none` is its own entry (MODEL+ARM), never a repeat of the model. Cells marked INVALID_CPU (the GPU guard
    saw a CPU fallback) are skipped."""
    scores, labels = {}, {}
    for out in outs:
        for results in sorted(Path(out).glob(f'{role}/*/{role}/*/*/results.jsonl')) + sorted(Path(out).glob(f'{role}/*/*/results.jsonl')):
            if any((parent / 'INVALID_CPU').exists() for parent in results.parents if Path(out) in parent.parents or parent == Path(out)):
                continue
            arm = results.parent.name
            model = results.parent.parent.name + ('' if arm == 'none' else '+' + arm)
            for line in results.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if not row.get('scored', True):
                    continue
                key = item_key(role, row)
                scores.setdefault(model, {}).setdefault(key, []).append(item_score(role, row))
                if role == 'qa':
                    labels[key] = row.get('label')
    return scores, labels


def role_score(role, per_item, labels, items):
    """Score of one model over ITEMS (a list, repeats allowed: bootstrap draws)."""
    means = [(i, statistics.mean(per_item[i])) for i in items if i in per_item]
    if not means:
        return None
    if role != 'qa':
        return statistics.mean(v for _, v in means)
    groups = [[v for i, v in means if labels.get(i) == label] for label in ('correct', 'defective')]
    rates = [statistics.mean(g) for g in groups if g]
    return statistics.mean(rates) if rates else None


def standings(role, outs, keep=3, draws=2000, seed=0):
    scores, labels = collect(role, outs)
    if not scores:
        return {'role': role, 'items': 0, 'models': [], 'advance': [], 'rerun': {}}
    union = set().union(*(set(v) for v in scores.values()))
    complete = {m for m in scores if len(scores[m]) >= 0.9 * len(union)}  # the rest are listed, flagged for a rerun
    common = sorted(set.intersection(*(set(scores[m]) for m in complete))) if complete else []  # paired comparison needs the same items
    rng = random.Random(seed)
    samples = [[rng.choice(common) for _ in common] for _ in range(draws)] if common else []
    point = {m: role_score(role, scores[m], labels, common) for m in scores}
    boot = {m: [role_score(role, scores[m], labels, s) for s in samples] for m in scores}

    def interval(values):
        values = sorted(v for v in values if v is not None)
        if not values:
            return [None, None]
        return [round(values[int(0.05 * (len(values) - 1))], 3), round(values[int(0.95 * (len(values) - 1))], 3)]

    ranked = sorted((m for m in complete if point[m] is not None), key=lambda m: (-point[m], m))  # ties: by name, so a cut is the same on every run
    leader = ranked[0] if ranked else None
    rows = []
    for m in ranked:
        diff = interval([a - b for a, b in zip(boot[m], boot[leader]) if a is not None and b is not None]) if m != leader else [0.0, 0.0]
        repeats = round(statistics.mean(len(v) for v in scores[m].values()), 2)
        rows.append({'model': m, 'score': round(point[m], 3), 'interval': interval(boot[m]), 'vs_leader': diff,
                     'items': len(common), 'repeats': repeats})
    advance = [r['model'] for r in rows if r['model'] == leader or (r['vs_leader'][1] is not None and r['vs_leader'][1] >= 0)][:keep]
    incomplete = {m: {'items': len(scores[m]), 'of': len(union)} for m in sorted(set(scores) - complete)}
    return {'role': role, 'items': len(common), 'models': rows, 'advance': advance, 'rerun': incomplete}


def table(result):
    lines = [f"## {result['role']} ({result.get('items', 0)} items in common)", '',
             '| Model | Score | 90% interval | vs leader (90%) | Repeats |', '|---|---|---|---|---|']
    for r in result['models']:
        lines.append(f"| {r['model']} | {r['score']} | {r['interval'][0]}–{r['interval'][1]} | "
                     f"{r['vs_leader'][0]}–{r['vs_leader'][1]} | {r['repeats']} |")
    lines += ['', 'Advance: ' + ', '.join(result['advance'])]
    if result.get('rerun'):
        lines.append('Rerun (under 90% of items scored): ' + ', '.join(f"{m} {v['items']}/{v['of']}" for m, v in result['rerun'].items()))
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('role', help=f'one of {", ".join(ROLES)}, or a public suite name written by harbor_rows.py')
    parser.add_argument('outs', nargs='+')
    parser.add_argument('--keep', type=int, default=3)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    result = standings(args.role, args.outs, keep=args.keep)
    print(json.dumps(result, indent=1) if args.json else table(result))


if __name__ == '__main__':
    main()
