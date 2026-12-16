"""Replay the factory's own atoms under another coder configuration (owner 2026-12-14: are the new coder settings,
reasoning xhigh, the publisher's sampling and no thinking cap, better than the old greedy/high/1024-cap ones?).

  replay.py pick CHANGES OUT [--limit N]      atoms the factory built, newest first: OUT/atoms.json
  replay.py run OUT ARM CODER.json [--seed S]  each atom on its own, from the commit it was built on: OUT/ARM/results.jsonl
  replay.py compare OUT                        per arm: accepted, first-try, attempts, minutes, coder tokens

An atom's start is the parent of its "atom test: ID" commit in its round's integration clone (accepted atoms), or the
round's final commit (an atom that ran out of attempts ends its round: the queue stops at it). The spec is the atom as
the planner wrote it; the run is `python -m gflo queue run` like the factory's, so the guard, the attempts and the
acceptance are the factory's own. Arms are independent directories, so an interrupted run resumes at its first atom
without a result."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def pick(changes, limit=30):
    """The atoms of every atom-loop round under CHANGES (REPO-N/RUN/engine/queue*), newest run first."""
    found = []
    for spec_path in sorted(Path(changes).glob('*/*/engine/queue*-spec.json'), key=lambda p: p.stat().st_mtime, reverse=True):
        queue = spec_path.parent / spec_path.name.replace('-spec.json', '')
        state, integration = queue / 'queue.json', queue / 'integration'
        if not state.is_file() or not (integration / '.git').is_dir():
            continue
        spec, done = json.loads(spec_path.read_text()), json.loads(state.read_text()).get('done', {})
        log = git(integration, 'log', '--format=%H %s', 'HEAD').splitlines()
        for step in spec['steps']:
            atom, result = step.get('atom'), done.get(step['id'])
            if not atom or not result or result.get('status') not in ('accepted', 'exhausted'):
                continue
            test_commit = next((line.split()[0] for line in log if line.split(' ', 1)[1] == f'atom test: {step["id"]}'), None)
            if result['status'] == 'accepted' and not test_commit:
                continue
            start = git(integration, 'rev-parse', f'{test_commit}^') if test_commit else git(integration, 'rev-parse', 'HEAD')
            found.append({'key': f'{spec_path.parts[-4]}/{spec_path.parts[-3]}/{queue.name}/{step["id"]}',
                          'integration': str(integration), 'start': start, 'atom': atom,
                          'pytest_args': spec.get('pytest_args', 'tests'), 'env': spec.get('env', []),
                          'original': {'status': result['status'], 'attempts': result.get('attempts')}})
            if len(found) >= limit:
                return found
    return found


def coder_tokens(state):
    """Completion and prompt tokens of every coder call under STATE (the queue's runs)."""
    prompt = completion = calls = 0
    complete = True
    for trajectory in Path(state).glob('*/attempts/*/trajectory.jsonl'):
        for line in trajectory.read_text(errors='replace').splitlines():
            row = json.loads(line)
            if row.get('event') == 'response':
                usage = (row.get('body') or {}).get('usage') or {}
                valid = all(type(usage.get(k)) is int and usage[k] >= 0 for k in ('prompt_tokens','completion_tokens'))
                if not valid:
                    complete = False
                    calls += 1
                    continue
                prompt, completion, calls = prompt + usage.get('prompt_tokens', 0), completion + usage.get('completion_tokens', 0), calls + 1
    return {'usage_complete': complete and calls > 0, 'calls': calls, 'prompt_tokens': prompt, 'completion_tokens': completion}


def delivery(ids, done):
    attempts = integrated = 0
    status = 'accepted'
    for key in ids:
        result = done.get(key, {})
        attempts += result.get('attempts') or 0
        if result.get('status') != 'accepted' or not result.get('commit'):
            status = 'exhausted' if result.get('status') == 'exhausted' else 'incomplete'
            break
        integrated += 1
    return dict(status=status, attempts=attempts, integrated=integrated)


def run(out, arm, coder, seed=None, environment_store=None, run_queue=None, only=None):
    out, atoms = Path(out), json.loads((Path(out) / 'atoms.json').read_text())
    config = json.loads(Path(coder).read_text())
    config.setdefault('worker', 'pi')
    if seed is not None and isinstance(config.get('sampling'), dict):
        config['sampling'] = dict(config['sampling'], seed=seed)
    folder = out / arm
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'coder.json').write_text(json.dumps(config, indent=1) + '\n')
    results = folder / 'results.jsonl'
    seen = {json.loads(line)['key'] for line in results.read_text().splitlines()} if results.exists() else set()
    for i, item in enumerate(atoms):
        if item["key"] in seen or (only is not None and i != only):
            continue
        work = folder / f'{i:03d}'
        repo = work / 'repo'
        subprocess.run(['rm', '-rf', str(work)], check=True)
        work.mkdir(parents=True)
        subprocess.run(['git', 'clone', '-q', item['integration'], str(repo)], check=True)
        git(repo, 'checkout', '-q', '-B', 'replay', item['start'])
        atoms_in_run = item["chain"] if "chain" in item else [item["atom"]]
        spec = {'repo': str(repo), 'pytest_args': item['pytest_args'], 'env': item['env'],
                "steps": [dict(id=a["id"], objective=a["behaviour"], atom=a) for a in atoms_in_run]}
        (work / 'spec.json').write_text(json.dumps(spec, indent=1) + '\n')
        started = time.monotonic()
        (run_queue or queue_run)(work / 'spec.json', work / 'queue', folder / 'coder.json', work / 'state', environment_store)
        state = work / 'queue' / 'queue.json'
        outcomes = json.loads(state.read_text())["done"] if state.exists() else {}
        done = delivery([a["id"] for a in atoms_in_run], outcomes) if "chain" in item else outcomes.get(item["atom"]["id"], {})
        row = {"steps": len(atoms_in_run), "integrated": done.get("integrated", int(bool(done.get("commit")))), 'key': item['key'], 'arm': arm, 'seed': seed, 'status': done.get('status', 'not run'),
               'attempts': done.get('attempts'), 'minutes': round((time.monotonic() - started) / 60, 1),
               'original': item['original'], **coder_tokens(work / 'state')}
        with results.open('a') as handle:
            handle.write(json.dumps(row) + '\n')
        print(json.dumps(row), flush=True)


def queue_run(spec, queue_out, coder, state, environment_store):
    command = [sys.executable, '-m', 'gflo', '--state', str(state), '--config', str(coder), 'queue', 'run', str(spec),
               '--out', str(queue_out)]
    if environment_store:
        command += ['--environment-store', str(environment_store)]
    subprocess.run(command, cwd=HERE.parents[1])


def compare(out):
    rows = {}
    for results in Path(out).glob('*/results.jsonl'):
        for line in results.read_text().splitlines():
            row = json.loads(line)
            rows.setdefault(row['arm'], []).append(row)
    table = {}
    for arm, items in sorted(rows.items()):
        n = len(items)
        accepted = [r for r in items if r['status'] == 'accepted']
        table[arm] = {'atoms': n, 'accepted': len(accepted), 'first_try': sum(r.get('attempts') == 1 for r in accepted),
                      'mean_minutes': round(sum(r['minutes'] for r in items) / n, 1) if n else None,
                      'completion_tokens_per_atom': round(sum(r['completion_tokens'] for r in items) / n) if n else None}
    return table


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('pick')
    p.add_argument('changes')
    p.add_argument('out')
    p.add_argument('--limit', type=int, default=30)
    r = sub.add_parser('run')
    r.add_argument('out')
    r.add_argument('arm')
    r.add_argument('coder')
    r.add_argument('--seed', type=int)
    r.add_argument('--environment-store', default=str(Path.home() / 'gflo-bench' / 'envs'))
    c = sub.add_parser('compare')
    c.add_argument('out')
    args = parser.parse_args(argv)
    if args.command == 'pick':
        atoms = pick(args.changes, args.limit)
        Path(args.out).mkdir(parents=True, exist_ok=True)
        (Path(args.out) / 'atoms.json').write_text(json.dumps(atoms, indent=1) + '\n')
        print(f'{len(atoms)} atoms')
    elif args.command == 'run':
        run(args.out, args.arm, args.coder, args.seed, args.environment_store)
    else:
        print(json.dumps(compare(args.out), indent=1))


if __name__ == '__main__':
    main()
