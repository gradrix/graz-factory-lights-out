#!/usr/bin/env python3
"""Skills-lab experiment planner (unit 31): decides the next action from the lab's state, nothing else.

  plan.py next [--lab ~/skills-lab]     print one JSON action: wait | cell | judge | promote | done
  plan.py new NAME --arms A,B,... [--n 24] [--k 3]    start an experiment (search split first)

An experiment (LAB/experiments/NAME.json) goes through stages:
  search   every arm and `none` on N search tasks, K runs each;
           an arm with a positive score difference that the agent opened in fewer than half its runs gets ARM+forced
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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))


def cell_dir(lab_dir, exp, split, arm):
    return Path(lab_dir) / 'runs' / f'{exp}-{split}-{arm.replace("+", "-")}'


def finished(d):
    log = d / 'harbor.log'
    return (d / 'rows.jsonl').exists() and log.exists() and log.read_text().rstrip().splitlines()[-1:] != [] and \
        log.read_text().rstrip().splitlines()[-1].startswith('cell ')


def rows_of(lab_dir, exp, split, arms):
    out = []
    for arm in arms:
        out += lab._read_rows([cell_dir(lab_dir, exp, split, arm) / 'rows.jsonl'])
    return out


def save(lab_dir, x):
    path = Path(lab_dir) / 'experiments' / f'{x["name"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(x, indent=1))


def next_action(lab_dir, x):
    """One action for experiment x (mutates x's stage and results; the caller saves it)."""
    name, stage = x['name'], x['stage']
    if stage in ('search', 'heldout'):
        arms = ['none'] + (x['arms'] if stage == 'search' else x['winners'])
        for arm in arms:
            d = cell_dir(lab_dir, name, stage, arm)
            if not (d / 'cell.json').exists():
                return {'action': 'cell', 'experiment': name, 'split': stage, 'arm': arm, 'out': str(d),
                        'tasks': str(Path(lab_dir) / 'lists' / f'{name}-{stage}.txt'), 'n': x['n'], 'k': x['k']}
            if not finished(d):
                return {'action': 'wait', 'why': f'cell {d.name} running'}
        rows = rows_of(lab_dir, name, stage, arms)
        results = {arm: lab.compare(rows, arm) for arm in arms if arm != 'none'}
        x.setdefault('results', {})[stage] = results
        if stage == 'search':
            forced = [arm + '+forced' for arm, r in results.items()
                      if not arm.endswith('+forced') and arm + '+forced' not in x['arms']
                      and (r['metrics']['score'] or {}).get('diff', 0) > 0 and (r.get('skill_opened_share') or 0) < 0.5]
            if forced:
                x['arms'] += forced
                return next_action(lab_dir, x)
            x['winners'] = [arm for arm, r in results.items() if r['verdict'] == 'helps']
            x['stage'] = 'heldout' if x['winners'] else 'done'
        else:
            x['confirmed'] = [arm for arm, r in results.items() if r['verdict'] == 'helps']
            x['stage'] = 'judge' if x['confirmed'] else 'done'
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


def current(lab_dir):
    """The oldest experiment not done, or None."""
    for path in sorted((Path(lab_dir) / 'experiments').glob('*.json'), key=lambda p: p.stat().st_mtime):
        x = json.loads(path.read_text())
        if x['stage'] != 'done':
            return x
    return None


def new(lab_dir, name, arms, n=24, k=3, suite=None):
    lab_dir = Path(lab_dir)
    suite = suite or lab_dir / 'suites' / 'skill2env-lite'
    tasks = lab.tasks_of(suite)
    (lab_dir / 'lists').mkdir(parents=True, exist_ok=True)
    for split in ('search', 'heldout'):
        chosen = lab.pick(tasks, n, split, ['standard'], ['python'])
        (lab_dir / 'lists' / f'{name}-{split}.txt').write_text(''.join(t['dir'] + '\n' for t in chosen))
    x = {'name': name, 'arms': list(arms), 'n': n, 'k': k, 'stage': 'search'}
    save(lab_dir, x)
    return x


def do_promote(lab_dir, x, arm, repo, terms=(), push=False, code=''):
    """Run promote.py's gates for ARM of experiment x; record the outcome in x and in LAB/promotions.jsonl."""
    import judge as judge_mod
    import promote
    judged = lab._read_rows([Path(lab_dir) / 'runs' / f'{x["name"]}-judge.jsonl'])
    j = judge_mod.compare([e for e in judged if e.get('judge') is not None], arm) if judged else None
    if j and j.get('diff') is None:
        j = None
    dirs = json.loads((Path(__file__).resolve().parent / 'arms.json').read_text())['arms'][arm.split('+')[0]]
    ops = Path(__file__).resolve().parents[1]
    outcomes = {}
    for d in dirs:  # an arm of several skills promotes each of them on the arm's evidence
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
    sub.add_parser('next')
    n = sub.add_parser('new')
    n.add_argument('name')
    n.add_argument('--arms', required=True)
    n.add_argument('--n', type=int, default=24)
    n.add_argument('--k', type=int, default=3)
    pr = sub.add_parser('promote')
    pr.add_argument('arm')
    pr.add_argument('--repo', required=True)
    pr.add_argument('--private-terms')
    pr.add_argument('--push', action='store_true')
    pr.add_argument('--code', default='')
    a = p.parse_args(argv)
    if a.command == 'promote':
        x = current(a.lab)
        terms = [s.strip() for s in Path(a.private_terms).read_text().splitlines() if s.strip()] if a.private_terms else []
        print(json.dumps(do_promote(a.lab, x, a.arm, a.repo, terms, a.push, a.code)))
        save(a.lab, x)
        return
    if a.command == 'new':
        print(json.dumps(new(a.lab, a.name, a.arms.split(','), a.n, a.k)))
        return
    x = current(a.lab)
    if x is None:
        print(json.dumps({'action': 'idle'}))
        return
    action = next_action(a.lab, x)
    save(a.lab, x)
    print(json.dumps(action))


if __name__ == '__main__':
    main()
