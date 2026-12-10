"""Role standings with uncertainty, and the mechanical cut to the next stage (unit 25, decision 017).

    standings.py ROLE OUT [OUT ...] [--keep N] [--json] [--items K1,K2,...] [--metric delivered|hidden]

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


def item_score(role, row, metric='delivered'):
    if 'reward' in row:  # a public suite through Harbor (harbor_rows.py): the verifier's reward, 0..1
        return min(max(float(row['reward'] or 0.0), 0.0), 1.0)
    if row.get('model_fault'):  # see fault(): an answer the model could not produce is a wrong answer
        return 0.0
    if role == 'coder' and metric == 'hidden':  # the hidden tests alone, ignoring the factory's accept (external baselines have no reviewer)
        return float(bool(row.get('hidden_pass')))
    if role == 'coder':  # shipped and correct: the factory delivered it and the hidden tests pass (a false accept is 0)
        return float(bool(row.get('hidden_pass')) and bool(row.get('delivered')) and not row.get('false_accept'))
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
    f2 = 5 * recall * precision / (4 * precision + recall)
    functions = row.get('function_recall')  # the functions to change, when the reference fix names any
    return f2 if functions is None else (f2 + functions) / 2


# Unscored rows whose error the model or its configuration caused (unit 25 validity audit, 2026-12-10): a chat-template
# failure, output the server could not parse as a tool call or as the schema. They count as wrong answers, because the
# factory would get no answer either. A request over the context window is a configuration fault (the registry's `c`):
# the row stays unscored and the cell is listed for a rerun once the configuration is fixed.
MODEL_FAULTS = ('While executing', 'The model produced output', 'Failed to parse tool call')


def fault(row):
    error = str(row.get('error') or '')
    if 'exceeds the available context' in error:
        return 'config'
    return 'model' if any(m in error for m in MODEL_FAULTS) else None


def item_key(role, row):
    return row.get('commit') if role == 'coder' else row['id']


def _unseeded(value):
    if isinstance(value, dict):
        return {k: _unseeded(v) for k, v in value.items() if k != 'seed'}
    return value


def setup_of(results, model):
    """What produced a cell, minus the repeat seed: its config.json and the model's registry entry and base config from
    the nearest identity.json above it (rolebench binds each OUT there). None for cells without them (Harbor rows)."""
    config = results.parent / 'config.json'
    identity = next((p / 'identity.json' for p in results.parents if (p / 'identity.json').exists()), None)
    found = json.loads(identity.read_text()) if identity else {}
    return _unseeded({'config': json.loads(config.read_text()) if config.exists() else None,
                      'registry': found.get('models', {}).get(model), 'base': found.get('base')})


COUNT_KEYS = {'qa': 'qa_count', 'researcher': 'research_count', 'orchestrator': 'plan_count', 'coder': 'coder_count'}


def recorded_count(results, role):
    """The number of items the run that wrote RESULTS was given, from the nearest identity.json (0 if not recorded)."""
    identity = next((p / 'identity.json' for p in results.parents if (p / 'identity.json').exists()), None)
    return json.loads(identity.read_text()).get('inputs', {}).get(COUNT_KEYS[role], 0) if identity else 0


def collect(role, outs, only=None, metric='delivered'):
    """{model: {item: [scores over repeats]}}, {item: label} (QA only) and the largest recorded suite size, from every OUT's cells of ROLE. A skill arm
    other than `none` is its own entry (MODEL+ARM), never a repeat of the model. Cells marked INVALID_CPU (the GPU guard
    saw a CPU fallback) are skipped. ONLY (a set of item keys) restricts the comparison to those items, e.g. the public gflo
    tasks an external baseline was allowed to see; the suite size is then len(ONLY)."""
    scores, labels, setups = {}, {}, {}
    expected = 0  # suite size the run folders recorded (rolebench claim, `<role>_count`); 0 when none did
    for out in outs:
        for results in sorted(Path(out).glob(f'{role}/*/{role}/*/*/results.jsonl')) + sorted(Path(out).glob(f'{role}/*/*/results.jsonl')):
            if any((parent / 'INVALID_CPU').exists() for parent in results.parents if Path(out) in parent.parents or parent == Path(out)):
                continue
            arm = results.parent.name
            model = results.parent.parent.name + ('' if arm == 'none' else '+' + arm)
            # Repeats only under the same settings: a cell whose config differs (other than the repeat seed) from the
            # model's earlier cells replaces them (later OUTs win), so e.g. a context fix is not averaged with old rows.
            setup = setup_of(results, results.parent.parent.name)
            expected = max(expected, recorded_count(results, role))
            if model in setups and setups[model] != setup:
                scores.pop(model, None)
            setups[model] = setup
            for line in results.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get('scored') is not True:  # fail closed: a row without the flag is not evidence
                    if fault(row) != 'model':
                        continue
                    row = dict(row, model_fault=True)
                key = item_key(role, row)
                if only is not None and key not in only:
                    continue
                scores.setdefault(model, {}).setdefault(key, []).append(item_score(role, row, metric))
                if role == 'qa':
                    labels[key] = row.get('label')
    return scores, labels, (len(only) if only is not None else expected)


QA_WEIGHTS = {'correct': 1, 'defective': 2}


def role_score(role, per_item, labels, items):
    """Score of one model over ITEMS (a list, repeats allowed: bootstrap draws)."""
    means = [(i, statistics.mean(per_item[i])) for i in items if i in per_item]
    if not means:
        return None
    if role != 'qa':
        return statistics.mean(v for _, v in means)
    # Cost-weighted: a defect let through (false accept) weighs twice a good patch sent back (false reject). The factory's
    # binding limit is false accepts (the gate allows one); a false reject costs a repair round. (Was: equal weights.)
    weighted = [(QA_WEIGHTS[label], statistics.mean(g)) for label in ('correct', 'defective')
                if (g := [v for i, v in means if labels.get(i) == label])]
    return sum(w * r for w, r in weighted) / sum(w for w, _ in weighted) if weighted else None


def standings(role, outs, keep=3, draws=2000, seed=0, only=None, metric='delivered'):
    scores, labels, expected = collect(role, outs, only, metric)
    if not scores:
        return {'role': role, 'items': 0, 'models': [], 'advance': [], 'rerun': {}}
    union = set().union(*(set(v) for v in scores.values()))
    # Complete against the suite size the runs recorded, not only the items someone answered: an item every model lost
    # (unscored) must not drop out of the denominator. The rest are listed, flagged for a rerun.
    size = max(len(union), expected)
    complete = {m for m in scores if len(scores[m]) >= 0.9 * size}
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
        mine, theirs = ([statistics.mean(scores[x][i]) for i in common] for x in (m, leader))
        rows.append({'model': m, 'score': round(point[m], 3), 'interval': interval(boot[m]), 'vs_leader': diff,
                     'items': len(common), 'repeats': repeats,
                     'wins': sum(a > b for a, b in zip(mine, theirs)), 'losses': sum(a < b for a, b in zip(mine, theirs))})
    eligible = [r for r in rows if r['model'] == leader or (r['vs_leader'][1] is not None and r['vs_leader'][1] >= 0)]
    # Every model tied with the last one kept advances too: a cut must not be decided by name (unit 25 audit).
    advance = [r['model'] for r in eligible if r in eligible[:keep] or (len(eligible) > keep and r['score'] == eligible[keep - 1]['score'])]
    incomplete = {m: {'items': len(scores[m]), 'of': size} for m in sorted(set(scores) - complete)}
    return {'role': role, 'items': len(common), 'models': rows, 'advance': advance, 'rerun': incomplete}


def paired(role, model, base_outs, new_outs, draws=2000, seed=0):
    """MODEL under a changed setup (NEW_OUTS) against itself before (BASE_OUTS), on the items both scored: mean
    difference new minus base and its 90% paired bootstrap interval. Used by gates: adopt a change only if the interval's
    upper bound is >= 0 (not shown worse), instead of a fixed threshold that sits inside the noise."""
    (base, labels, _), (new, _, _) = collect(role, base_outs), collect(role, new_outs)
    if model not in base or model not in new:
        return {'model': model, 'items': 0, 'diff': None, 'interval': [None, None]}
    common = sorted(set(base[model]) & set(new[model]))
    rng = random.Random(seed)
    one = lambda items: role_score(role, new[model], labels, items) - role_score(role, base[model], labels, items)
    boots = sorted(one(s) for s in ([rng.choice(common) for _ in common] for _ in range(draws)))
    return {'model': model, 'items': len(common), 'diff': round(one(common), 3),
            'interval': [round(boots[int(0.05 * (draws - 1))], 3), round(boots[int(0.95 * (draws - 1))], 3)]}


def table(result):
    lines = [f"## {result['role']} ({result.get('items', 0)} items in common)", '',
             '| Model | Score | 90% interval | vs leader (90%) | Items won/lost vs leader | Repeats |', '|---|---|---|---|---|---|']
    for r in result['models']:
        lines.append(f"| {r['model']} | {r['score']} | {r['interval'][0]}–{r['interval'][1]} | "
                     f"{r['vs_leader'][0]}–{r['vs_leader'][1]} | {r['wins']}/{r['losses']} | {r['repeats']} |")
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
    parser.add_argument('--items', help='comma-separated item keys (coder: commits) to compare on, e.g. the public gflo tasks')
    parser.add_argument('--metric', choices=('delivered', 'hidden'), default='delivered',
                        help='coder: delivered (factory accepted and hidden tests pass) or hidden (hidden tests alone)')
    parser.add_argument('--against', nargs=2, metavar=('MODEL', 'BASE_OUT'),
                        help='paired difference of MODEL in OUTS against itself in BASE_OUT (JSON)')
    args = parser.parse_args()
    if args.against:
        print(json.dumps(paired(args.role, args.against[0], [args.against[1]], args.outs)))
        return
    only = set(args.items.split(',')) if args.items else None
    result = standings(args.role, args.outs, keep=args.keep, only=only, metric=args.metric)
    print(json.dumps(result, indent=1) if args.json else table(result))


if __name__ == '__main__':
    main()
