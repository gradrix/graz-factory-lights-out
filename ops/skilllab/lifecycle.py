"""Private, reversible skill selection on a single model. Never publish or remove sources."""
import json
import math
import os
from pathlib import Path
import tempfile

if __package__:
    from . import evidence
else:
    import evidence


def direction(rows, arm, k, names):
    """Require agreement of per-task pass counts and the existing paired score analysis."""
    if k < 3 or len(set(names)) < 10 or len(names) != len(set(names)):
        return 'hold'
    rows = [r for r in rows if r['arm'] in ('none', arm)]
    if any(not r.get('trial') or r.get('exception') or r.get('reward_valid') is not True
           or type(r.get('passed')) is not bool or type(r.get('score')) not in (int, float)
           or not 0 <= r['score'] <= 1 or (r['arm'] == arm and r.get('skill_read_verified') is not True)
           for r in rows):
        return 'hold'
    result = evidence.assess(rows, arm, k, names)
    if result['finding'] not in ('Quality candidate', 'Regression'):
        return 'hold'
    deltas = {}
    for r in rows:
        key = r['task']
        deltas[key] = deltas.get(key, 0) + (1 if r['arm'] == arm else -1) * int(r['passed'])
    wins = sum(d > 0 for d in deltas.values())
    losses = sum(d < 0 for d in deltas.values())
    n = wins + losses
    # Two-sided exact sign test on tasks, never treat repeats as independent tasks.
    if 2 * sum(math.comb(n, i) for i in range(min(wins, losses) + 1)) / 2**n > .05:
        return 'hold'
    if wins > losses and result['finding'] == 'Quality candidate':
        return 'active'
    if wins < losses and result['finding'] == 'Regression' and result['score']['high90'] < 0:
        return 'retired'
    return 'hold'


def decide(root, experiment, arm, cells):
    """Both splits must independently agree about an identical unforced skill revision."""
    if experiment.get('research_only') or experiment.get('heldout_is_replication') or '+' in arm:
        return 'hold'
    dirs = json.loads(Path(__file__).with_name('arms.json').read_text())['arms'].get(arm, [])
    if len(dirs) != 1:
        return 'hold'
    revision = evidence.digest([evidence.tree(Path(__file__).resolve().parents[1] / dirs[0])])
    model = experiment['model']
    seen, decisions, runtimes = set(), [], set()
    for split in ('search', 'heldout'):
        base, candidate, rows = cells[split]
        names = candidate.get('names', [])
        if (not names or seen.intersection(names) or candidate.get('revision') != revision
                or not candidate.get('protocol') or not candidate.get('runtime')
                or base.get('arm') != 'none' or candidate.get('arm') != arm
                or any(base.get(key) != candidate.get(key) for key in ('names', 'protocol', 'runtime'))
                or candidate.get('model') != model or base.get('model') != model):
            return 'hold'
        seen.update(names)
        runtimes.add(candidate['runtime'])
        decisions.append(direction(rows, arm, experiment['k'], names))
    if len(runtimes) != 1 or decisions[0] != decisions[1] or decisions[0] == 'hold':
        return 'hold'
    folder = Path(root) / 'local-skills'
    folder.mkdir(exist_ok=True, parents=True)
    target = folder / (evidence.digest([model, revision]) + '.json')
    with tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False) as f:
        json.dump(dict(state=decisions[0], experiment=experiment['name'], arm=arm,
                       model=model, revision=revision), f)
    os.replace(f.name, target)
    return decisions[0]


def active(folder, model, source):
    revision = evidence.digest([evidence.tree(source)])
    path = Path(folder) / (evidence.digest([model, revision]) + '.json')
    if not path.is_file():
        return False
    record = json.loads(path.read_text())
    return (record.get('state') == 'active' and record.get('revision') == revision
            and record.get('model') == model)
