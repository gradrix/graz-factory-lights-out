#!/usr/bin/env python3
"""Skills-lab experiment planner (unit 31): decides the next action from the lab's state, nothing else.

  plan.py next [--lab ~/skills-lab]     print one JSON action: wait | cell | judge | promote | done
  plan.py next --lane build              the same, for the experiments of one lane (a second runner works a lane)
  plan.py new NAME --arms A,B,... [--n 24] [--k 3] [--suite DIR] [--all-tasks] [--lane L] [--priority P]
                                        start an experiment (search split first); --suite: its own Harbor suite
                                        (default LAB/suites/skill2env-lite-net); --all-tasks: every task of a small
                                        suite in both splits, so held-out is a fresh replication on the same tasks
                                        (it guards against chance, not against a skill fitted to the tasks)

An experiment (LAB/experiments/NAME.json) goes through stages:
  search   every arm and `none` on N search tasks, K runs each;
           a positive arm gets ARM+forced if all runs were audited and fewer than half verified an entry read
           (told to read its skills first), so content and triggering are told apart;
  heldout  the arms whose search verdict is `helps`, and `none`, on N held-out tasks (never used to choose);
  judge    the hosted judge grades the held-out runs of those arms and `none`;
  promote  promote.py for every arm still `helps` on held-out (its gates decide);
  done     the outcome is in the experiment file.
Cells live in LAB/runs/<experiment>-<split>-<arm>; a cell counts as finished when its rows file exists and its log
ends with the cell line. The task lists are LAB/lists/<experiment>-<split>.txt, picked once.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402
import evidence

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))


def cell_dir(lab_dir, exp, split, arm):
    return Path(lab_dir) / 'runs' / f'{exp}-{split}-{arm.replace("+", "-")}'


def finished(d):
    """A cell is finished when its rows are written and its log ends with a clean "cell ARM exit 0, N rows"."""
    log = Path(d) / 'harbor.log'
    if not ((Path(d) / 'rows.jsonl').exists() and log.exists()):
        return False
    lines = log.read_text().rstrip().splitlines()
    if not (lines and lines[-1].startswith('cell ') and ' exit 0, ' in lines[-1]):
        return False
    # every listed task must be done: a task whose marker was removed (its runs were void) runs again
    meta = lab_json(Path(d) / 'cell.json')
    tasks = Path(meta.get('tasks') or '')
    if (Path(d) / 'done').is_dir() and tasks.is_file():
        return all((Path(d) / 'done' / t).exists() for t in tasks.read_text().split())
    return True


def lab_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def rows_of(lab_dir, exp, split, arms):
    out = []
    for arm in arms:
        out += lab._read_rows([cell_dir(lab_dir, exp, split, arm) / 'rows.jsonl'])
    return out


def save(lab_dir, x):
    import time
    x.setdefault('created', time.time())
    path = Path(lab_dir) / 'experiments' / f'{x["name"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(x, indent=1))


def cell_of(lab_dir, x, split, arm):
    """The cell directory of an arm: a reused one (x['reuse']['split:arm'], e.g. the base experiment's none) or own."""
    reused = (x.get('reuse') or {}).get(f'{split}:{arm}')
    return Path(reused) if reused else cell_dir(lab_dir, x['name'], split, arm)


def tasks_file(lab_dir, x, split):
    return (x.get('lists') or {}).get(split) or str(Path(lab_dir) / 'lists' / f'{x["name"]}-{split}.txt')


def next_action(lab_dir, x):
    """One action for experiment x (mutates x's stage and results; the caller saves it). The runner carries out one
    action at a time, so a cell that is not finished when it asks was interrupted: it is issued again and resumes."""
    if x.get('kind') == 'explore':
        import skillexplore as explore
        return explore.next_action(lab_dir, x)
    name, stage = x['name'], x['stage']
    if stage in ('search', 'heldout'):
        arms = ['none'] + (x['arms'] if stage == 'search' else x['winners'])
        for arm in arms:
            d = cell_of(lab_dir, x, stage, arm)
            if not finished(d):
                action = {'action': 'cell', 'experiment': name, 'split': stage, 'arm': arm, 'out': str(d),
                          'tasks': tasks_file(lab_dir, x, stage), 'n': x['n'], 'k': x['k']}
                if x.get('suite'):
                    action['suite'] = x['suite']
                if x.get('model'):
                    action['model'] = x['model']
                skills = (x.get('skills') or {}).get(arm.split('+')[0])
                return dict(action, skills=skills) if skills else action
        rows = []
        for arm in arms:
            rows += lab._read_rows([cell_of(lab_dir, x, stage, arm) / 'rows.jsonl'])
        results = {arm: lab.compare(rows, arm) for arm in arms if arm != 'none'}
        # Old experiments retain their historical semantics. Never mix signed and legacy evidence for promotion.
        inputs = {a: lab_json(cell_of(lab_dir, x, stage, a) / 'inputs.json') for a in arms}
        if any(inputs.values()) or x.get('requires_fingerprint'):
            for arm, result in results.items():
                meta = inputs[arm]
                finding = evidence.assess(rows, arm, x['k'], meta.get('names'))
                result['evidence'] = finding
                result['revision'] = meta.get('revision')
                if (not meta.get('protocol') or meta['protocol'] != inputs['none'].get('protocol')
                        or finding['finding'] in ('Regression', 'Incomplete', 'Pilot only')):
                    result['verdict'] = 'incompatible or incomplete'
                elif stage == 'heldout':
                    search = x['results']['search'][arm]
                    if (search.get('revision') != result['revision'] or
                            set(meta['names']) & set(lab_json(cell_of(lab_dir, x, 'search', arm) / 'inputs.json').get('names', []))):
                        result['verdict'] = 'replication only'
        x.setdefault('results', {})[stage] = results
        if x.get('local_lifecycle'):
            import lifecycle
            if stage == 'search':
                # Include suspected regressions in independent confirmation.
                x['winners'] = [a for a in results if lifecycle.direction(
                    rows, a, x['k'], inputs[a].get('names', [])) != 'hold']
                x['lifecycle'] = {a: 'hold' for a in results}
                x['stage'] = 'heldout' if x['winners'] else 'done'
            else:
                for a in results:
                    cells = {}
                    for split in ('search', 'heldout'):
                        folders = [cell_of(lab_dir, x, split, label) for label in ('none', a)]
                        cells[split] = (*[lab_json(d/'inputs.json') for d in folders],
                                        lab._read_rows([d/'rows.jsonl' for d in folders]))
                    x['lifecycle'][a] = lifecycle.decide(lab_dir, x, a, cells)
                x['stage'] = 'done'
            return next_action(lab_dir, x)
        # Replay both revisions on the same independent split, regardless of search outcomes.
        if stage == 'search' and x.get('upstream') and x.get('research_only'):
            x['winners'] = list(x['arms'])
            x['stage'] = 'done' if x.get('heldout_is_replication') else 'heldout'
            return next_action(lab_dir, x)
        if stage == 'search' and x.get('screen'):
            x['screen_result'] = screen_step(lab_dir, x)
            x['stage'] = 'done'
            return next_action(lab_dir, x)
        if stage == 'search':
            forced = [arm + '+forced' for arm, r in results.items()
                      if not arm.endswith('+forced') and arm + '+forced' not in x['arms']
                      and r['verdict'] != 'incompatible or incomplete'
                      and (r['metrics']['score'] or {}).get('diff', 0) > 0
                      and r['skill_read_verified_share'] is not None and r['skill_read_verified_share'] < 0.5]
            if forced:
                x['arms'] += forced
                return next_action(lab_dir, x)
            x['winners'] = [arm for arm, r in results.items() if r['verdict'] == 'helps']
            x['winners'] += [a for a, r in results.items() if r['verdict'] == 'no evidence' and r.get('evidence', {}).get('finding') == 'Efficiency candidate']
            x['stage'] = 'heldout' if x['winners'] else 'done'
        else:
            x['confirmed'] = [arm for arm, r in results.items() if r['verdict'] == 'helps']
            x['stage'] = 'judge' if x['confirmed'] and not x.get('research_only') else 'done'
        return next_action(lab_dir, x)
    if stage == 'judge':
        judged = Path(lab_dir) / 'runs' / f'{name}-judge.jsonl'
        arms = ['none'] + x['confirmed']
        expected = len(rows_of(lab_dir, name, 'heldout', arms))
        have = len([e for e in lab._read_rows([judged]) if e.get('judge') is not None]) if judged.exists() else 0
        rounds = Path(lab_dir) / 'runs' / f'{name}-judge-rounds.log'  # one line per round the judge really ran
        attempts = len(rounds.read_text().splitlines()) if rounds.exists() else 0
        if have < expected and attempts < 3:
            return {'action': 'judge', 'experiment': name, 'arms': arms, 'out': str(judged), 'rounds': str(rounds),
                    'suite': x.get('suite') or str(Path(lab_dir) / 'suites' / 'skill2env-lite'),
                    'jobs': [str(cell_dir(lab_dir, name, 'heldout', a) / 'jobs') for a in arms],
                    'rows': [str(cell_dir(lab_dir, name, 'heldout', a) / 'rows.jsonl') for a in arms]}
        x['stage'] = 'promote'
        return next_action(lab_dir, x)
    if stage == 'promote':
        pending = [a for a in x['confirmed'] if a not in x.get('promotion', {})]
        if pending:
            return {'action': 'promote', 'experiment': name, 'arm': pending[0]}
        x['stage'] = 'done'
    return {'action': 'done', 'experiment': name, 'winners': x.get('winners', []), 'confirmed': x.get('confirmed', []),
            'promotion': x.get('promotion', {})}


def headroom(rows):
    """Tasks the model does not always solve (a valid run under 1.0): only these can show a skill's gain. A task
    with no valid run at all says nothing and is left out."""
    seen, short = set(), set()
    for r in rows:
        if r.get('score') is None or r.get('reward_valid') is False:
            continue
        t = r['task'].split('/')[-1]
        seen.add(t)
        if r['score'] < 1:
            short.add(t)
    return sorted(short & seen)


def reserve_holdout(pool, count, seed):
    """Choose from tasks with no observed outcomes before selecting another screen batch."""
    unique = list(dict.fromkeys(pool))
    reserved = sorted(unique, key=lambda t: evidence.digest([seed, t]))[:count]
    return [t for t in unique if t not in reserved], reserved


def screen_step(lab_dir, x):
    """A no-skill screen batch is finished (x['screen'] set). Pool every batch so far; with enough headroom tasks
    (or the pool or the cap used up) queue the skill experiment x['screen']['then'] on them, split by a salted hash
    into search and held-out, plus any from-scratch writers; otherwise queue the next batch of the pool."""
    import hashlib
    s = x['screen']
    lab_dir = Path(lab_dir)
    names = list(s.get('chain', [])) + [x['name']]
    rows, screened = [], set()
    for n in names:
        rows += rows_of(lab_dir, n, 'search', ['none'])
        e = lab_json(lab_dir / 'experiments' / f'{n}.json') if n != x['name'] else x
        f = Path(tasks_file(lab_dir, e, 'search'))
        screened |= set(f.read_text().split()) if f.exists() else set()
    found = headroom(rows)
    want = s.get('search', 24) + s.get('heldout', 16)
    pool = [t for t in Path(s['pool']).read_text().split() if t not in screened] if s.get('pool') else []
    root = s.get('root', names[0])
    if 'reserved' not in s:
        pool, fresh = reserve_holdout(pool, s.get('reserve', 0), root)
        s['reserved'] = fresh
    else:
        fresh = s['reserved']
        pool = [t for t in pool if t not in fresh]
    reserve = s.get('reserve', 0)
    if reserve and (reserve != s.get('heldout', 16) or len(set(fresh)) != reserve or len(fresh) != reserve):
        return {'headroom': len(found), 'screened': len(screened), 'stopped': 'insufficient unseen tasks'}
    if set(fresh) & screened:
        raise ValueError('Reserved tasks were already screened')
    want -= min(len(fresh), s.get('heldout', 16))
    if len(found) < want and pool and len(screened) < s.get('max', 200):
        batch = pool[:min(s.get('batch', 40), s.get('max', 200)-len(screened))]
        name = f'{root}-{len(names) + 1}'
        listing = lab_dir / 'lists' / f'{name}-search.txt'
        listing.parent.mkdir(parents=True, exist_ok=True)
        listing.write_text(''.join(t + '\n' for t in batch))
        y = {'name': name, 'arms': [], 'n': len(batch), 'k': x['k'], 'stage': 'search', 'lists': {'search': str(listing)},
             'screen': dict(s, chain=names, root=root), 'note': f'no-skill screen batch {len(names) + 1} ({len(found)} headroom tasks of {want} so far)'}
        y.update({k: x[k] for k in ('suite', 'lane', 'priority', 'model', 'research_only') if x.get(k)})
        save(lab_dir, y)
        return {'headroom': len(found), 'screened': len(screened), 'next': name}
    then = dict(s.get('then') or {})
    if len(found) < s.get('min', 16) or not then.get('name'):
        return {'headroom': len(found), 'screened': len(screened), 'stopped': 'too few headroom tasks' if then.get('name') else 'no follow-up set'}
    order = sorted(found, key=lambda t: hashlib.sha256(f'{root}:{t}'.encode()).hexdigest())
    n_search = min(s.get('search', 24), round(len(order) * s.get('search', 24) / want))
    lists = {}
    for split, chosen in (('search', order[:n_search]), ('heldout', (fresh + order[n_search:])[:s.get('heldout', 16)])):
        f = lab_dir / 'lists' / f'{then["name"]}-{split}.txt'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(''.join(t + '\n' for t in chosen))
        lists[split] = str(f)
    y = {'name': then['name'], 'arms': list(then.get('arms', [])), 'n': n_search, 'k': then.get('k', 3), 'stage': 'search',
         'lists': lists, 'from_screen': names, 'note': f'{len(found)} headroom tasks from {len(screened)} screened'}
    if reserve or x.get('research_only'):
        y.update(unfiltered_holdout=fresh, research_only=True)
    y.update({k: x[k] for k in ('suite', 'lane', 'model') if x.get(k)})
    if then.get('priority'):
        y['priority'] = then['priority']
    save(lab_dir, y)
    import skillexplore
    for w in then.get('scratch', []):
        skillexplore.new(lab_dir, w['name'], 'none', y['name'], scratch=w['skill'], words=w.get('words', 400),
                         priority=w.get('priority', 1))
    return {'headroom': len(found), 'screened': len(screened), 'queued': y['name'],
            'scratch': [w['name'] for w in then.get('scratch', [])]}


def pending(lab_dir, lane=''):
    """Experiments of a lane not done: highest priority first, then oldest. Lane '' is the main runner's."""
    found = []
    for path in (Path(lab_dir) / 'experiments').glob('*.json'):
        x = json.loads(path.read_text())
        if not x.get('paused') and x['stage'] != 'done' and x.get('lane', '') == (lane or ''):
            found.append((-x.get('priority', 0), 0 if x['stage'] == 'heldout' else 1, x.get('created', path.stat().st_mtime), x['name'], x))
    return [x for *_, x in sorted(found, key=lambda f: f[:-1])]


def current(lab_dir):
    """The first experiment not done (by priority, then age), or None."""
    xs = pending(lab_dir)
    return xs[0] if xs else None


def next_overall(lab_dir, lane=''):
    """The first action of the highest-priority experiment that can act; a blocked one (waiting for another
    experiment's cells) lets the next one run."""
    blocked = []
    for x in pending(lab_dir, lane):
        action = next_action(lab_dir, x)
        if action['action'] == 'cell':
            # A deployment may replace LAB/code between tasks. Keep the same implementation
            # as the control, including when a previously started cell is resumed.
            control = cell_of(lab_dir, x, action['split'], 'none')
            pins = {code for folder in (control, Path(action['out']))
                    if (code := lab_json(folder/'cell.json').get('code'))
                    and re.fullmatch(r'code-[0-9a-f]{7,40}', code)}
            if len(pins) > 1:
                blocked.append(f"{x['name']}: cell and baseline have different snapshots")
                continue
            if pins:
                action['snapshot'] = pins.pop()
        save(lab_dir, x)
        if action['action'] == 'blocked':
            blocked.append(action['why'])
            continue
        if action['action'] == 'done':
            continue
        return action
    return {'action': 'idle', 'blocked': blocked}


def new(lab_dir, name, arms, n=24, k=3, suite=None, all_tasks=False, lane='', priority=0, model=None, research_only=False, local_lifecycle=False):
    lab_dir = Path(lab_dir)
    own = suite is not None
    suite = Path(suite) if own else lab_dir / 'suites' / 'skill2env-lite'
    tasks = lab.tasks_of(suite)
    (lab_dir / 'lists').mkdir(parents=True, exist_ok=True)
    declared = own and any(t.get('split') for t in tasks)  # the suite fixes its held-out tasks (task.toml split)
    for split in ('search', 'heldout'):
        if declared:
            chosen = [t for t in tasks if (t.get('split') or 'search') == split]
        else:
            chosen = tasks if all_tasks else lab.pick(tasks, n, split, ['standard'], ['python'])
        (lab_dir / 'lists' / f'{name}-{split}.txt').write_text(''.join(t['dir'] + '\n' for t in chosen))
    x = {'name': name, 'arms': list(arms), 'n': sum((t.get('split') or 'search') == 'search' for t in tasks) if declared else len(tasks) if all_tasks else n, 'k': k, 'stage': 'search'}
    if local_lifecycle:
        if research_only or not model or model.startswith('codex:') or k < 3 or (all_tasks and not declared):
            raise ValueError('Local lifecycle needs a named local model, separate splits and at least three repeats')
        x['local_lifecycle'] = True
    x['requires_fingerprint'] = True
    if research_only:
        x['research_only'] = True
    if own:
        x['suite'] = str(suite)
    if all_tasks and not declared:
        x['heldout_is_replication'] = True
    if lane:
        x['lane'] = lane
    if priority:
        x['priority'] = priority
    if model:
        x['model'] = model  # the router model the agent uses (default qwen4-35b, cell.sh)
    save(lab_dir, x)
    return x


def publication_block(x, arm, sources):
    if x.get('local_lifecycle') or x.get('research_only') or x.get('heldout_is_replication'):
        return 'Independent confirmation required'
    if len(sources) != 1:
        return 'A bundle result cannot promote individual components'
    revisions = [x['results'][stage][arm].get('revision') for stage in ('search','heldout')]
    if (any(revisions) or x.get('requires_fingerprint')) and revisions != [evidence.digest([evidence.tree(sources[0])])]*2:
        return 'The source does not match both evaluated revisions'
    return None


def do_promote(lab_dir, x, arm, repo, terms=(), push=False, code=''):
    """Run promote.py's gates for ARM of experiment x; record the outcome in x and in LAB/promotions.jsonl."""
    import judge as judge_mod
    import promote
    judged = lab._read_rows([Path(lab_dir) / 'runs' / f'{x["name"]}-judge.jsonl'])
    j = judge_mod.compare([e for e in judged if e.get('judge') is not None], arm) if judged else None
    if j and j.get('diff') is None:
        j = None
    ops = Path(__file__).resolve().parents[1]
    variant = (x.get('skills') or {}).get(arm.split('+')[0])
    if variant:  # an explored text: the skill directories under LAB/variants/<arm>/
        dirs = [str(p) for p in sorted(Path(variant).iterdir()) if (p / 'SKILL.md').exists()]
    else:
        dirs = json.loads((Path(__file__).resolve().parent / 'arms.json').read_text())['arms'][arm.split('+')[0]]
    outcomes = {}
    blocked = publication_block(x, arm, [ops/d for d in dirs])
    if blocked:
        outcomes[arm] = {'promoted':False, 'notes':[blocked]}
        x.setdefault('promotion', {})[arm] = outcomes
        return outcomes
    for d in dirs:
        ok, notes = promote.promote(ops / d, x['results']['search'][arm], x['results']['heldout'][arm], j, repo,
                                    terms, source=d, code=code, push=push)
        outcomes[Path(d).name] = {'promoted': ok, 'notes': notes}
        if ok:
            with (Path(lab_dir) / 'promotions.jsonl').open('a') as f:
                f.write(json.dumps({'skill': Path(d).name, 'arm': arm, 'experiment': x['name'],
                                    'at': __import__('time').strftime('%Y-%m-%d'), 'note': notes[0]}) + '\n')
    x.setdefault('promotion', {})[arm] = outcomes
    return outcomes


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--lab', default=str(LAB))
    sub = p.add_subparsers(dest='command', required=True)
    nx = sub.add_parser('next')
    nx.add_argument('--lane', default='')
    n = sub.add_parser('new')
    n.add_argument('name')
    n.add_argument('--arms', required=True)
    n.add_argument('--local-lifecycle', action='store_true', help='update private skill eligibility without publication')
    n.add_argument('--ablate', action='store_true', help='include individual and leave-one-out controls, no publication')
    n.add_argument('--n', type=int, default=24)
    n.add_argument('--k', type=int, default=3)
    n.add_argument('--suite')
    n.add_argument('--all-tasks', action='store_true')
    n.add_argument('--lane', default='')
    n.add_argument('--priority', type=int, default=0)
    n.add_argument('--model', help='router model for the agent (default qwen4-35b)')
    pr = sub.add_parser('promote')
    pr.add_argument('arm')
    pr.add_argument('--repo', required=True)
    pr.add_argument('--private-terms')
    pr.add_argument('--push', action='store_true')
    pr.add_argument('--code', default='')
    pr.add_argument('--experiment', required=True)
    a = p.parse_args(argv)
    if a.command == 'promote':
        x = json.loads((Path(a.lab) / 'experiments' / f'{a.experiment}.json').read_text())
        terms = [s.strip() for s in Path(a.private_terms).read_text().splitlines() if s.strip()] if a.private_terms else []
        print(json.dumps(do_promote(a.lab, x, a.arm, a.repo, terms, a.push, a.code)))
        save(a.lab, x)
        return
    if a.command == 'new':
        arms = a.arms.split(',')
        if a.ablate:
            from components import registry, variants
            arms = list(dict.fromkeys(v for a0 in arms for v in variants(a0, registry()[a0])))
        print(json.dumps(new(a.lab, a.name, arms, a.n, a.k, a.suite, a.all_tasks, a.lane, a.priority, a.model, a.ablate, a.local_lifecycle)))
        return
    print(json.dumps(next_overall(a.lab, a.lane)))


if __name__ == '__main__':
    main()
