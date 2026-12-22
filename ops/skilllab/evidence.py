"""Common screening evidence. A candidate still requires independent confirmation."""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

if __package__:
    from . import lab
else:
    import lab


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def tree(path):
    path = Path(path)
    if not path.is_dir():
        raise ValueError(f'Missing directory {path}')
    return digest([(str(p.relative_to(path)), hashlib.sha256(p.read_bytes()).hexdigest())
                   for p in sorted(path.rglob('*')) if p.is_file() and '__pycache__' not in p.parts])


def freeze(path, value):
    try:
        with path.open('x') as f:
            json.dump(value, f, sort_keys=True)
    except FileExistsError:
        if json.loads(path.read_text()) != value:
            raise ValueError(f'Inputs changed since {path}. Start a new run.')


def assess(rows, arm, k, expected=None):
    groups = [[r for r in rows if r['arm'] == name] for name in ('none', arm)]
    counts = [Counter(r['task'] for r in g) for g in groups]
    result = {'finding': 'Incomplete'}
    if (not counts[0] or counts[0] != counts[1] or set(counts[0].values()) != {k}
            or (expected is not None and {t.split('/')[-1] for t in counts[0]} != set(expected))):
        return result
    for group in groups:
        trials = [(r["task"],r["trial"]) for r in group if r.get("trial")]
        if trials and len(set(trials)) != len(group):
            return result
    paired = groups[0] + groups[1]
    if any(r.get('reward_valid') is False or r.get('score') is None or r.get('passed') is None for r in paired):
        return result
    report = lab.compare(paired, arm)
    score, passed = (report['metrics'][m] for m in ('score', 'passed'))
    result.update(score=score, passed=passed, finding='Inconclusive')
    if len(counts[0]) < 3 or k < 2:
        result['finding'] = 'Pilot only'
        return result
    if report['verdict'] == 'hurts' or passed['high90'] < 0:
        result['finding'] = 'Regression'
    elif report['verdict'] == 'helps':
        result['finding'] = 'Quality candidate'
    if any((r.get('tokens_in') or 0) <= 0 or (r.get('tokens_out') or 0) <= 0 for r in paired):
        return result
    costs = []
    for group in groups:
        successes = sum(r['passed'] for r in group)
        costs.append(sum(r['tokens_in'] + r['tokens_out'] for r in group) / successes if successes else None)
    result['tokens_per_success'] = costs
    # Screening margin, never a deployment criterion. Count the cost of unsuccessful attempts too.
    if (result['finding'] == 'Inconclusive' and len(counts[0]) >= 20 and k >= 2
            and min(score['low90'], passed['low90']) >= -.02 and all(costs) and costs[1] < costs[0]):
        diff = lab.paired([dict(r, total=r['tokens_in'] + r['tokens_out']) for r in paired], arm, 'none', 'total')
        if diff['high90'] < 0:
            result['finding'] = 'Efficiency candidate'
    return result


if __name__ == '__main__':
    out, tasks, suite, model, effort, context, pi, timeout, repeats, code, arm, *dirs = sys.argv[1:]
    names = Path(tasks).read_text().split()
    if not names or len(set(names)) != len(names):
        raise ValueError('Expected distinct tasks')
    protocol = dict(tasks=[(t, tree(Path(suite)/t)) for t in names], model=model, effort=effort,
                    context=context, pi=pi, timeout=timeout, repeats=repeats, code=code)
    path = Path(out)/'inputs.json'
    meta = dict(protocol=digest(protocol), revision=digest([tree(d) for d in dirs]), arm=arm, names=names)
    if not path.exists() or 'runtime' in json.loads(path.read_text()):
        meta.update(model=model, runtime=digest({k:v for k,v in protocol.items() if k != 'tasks'}))
    freeze(path, meta)


def local_only(config):
    models = [config.get('model'), config.get('review_model'), *config.get('roles', {}).values()]
    if (config.get('mode', 'local') != 'local' or config.get('worker') == 'codex'
            or any(str(model).startswith('codex:') for model in models)):
        raise ValueError('Paired evaluation requires local models in every role')


def publish(out, report):
    tmp = out/'factory-report.tmp'
    tmp.write_text(json.dumps(report, indent=2))
    tmp.replace(out/'factory-report.json')
