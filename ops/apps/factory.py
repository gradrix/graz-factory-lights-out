"""Let the factory build a static app, then ship it: run → stage the browser tests → repair round or deploy.

  factory.py NAME TASK_DIR TESTS --config CONFIG [--state DIR] [--rounds 3] [--stage-only]

TASK_DIR holds a gflo task (task.json, source/, acceptance/) whose objective describes the app; TESTS holds the
end-to-end browser tests, which the model never sees. Each round runs `python3 -m gflo run` (the worker builds the app
in its sandbox, the task's static checks and the reviewer accept or repair it), copies the accepted workspace's static
files into a release, and stages them with ops/apps/ship.py. Failing browser tests become the next round's repair note,
appended to the objective. Once staging passes, ship.py deploys to https://NAME.apps.lmgx.site/ (unless --stage-only).
Rounds are logged to TASK_DIR/rounds.jsonl.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import ship  # noqa: E402

NOTE = ('\n\nREPAIR NOTE (round {round}): your previous version was accepted by the static checks but failed the '
        'end-to-end browser tests on a staging server with the same content policy. Their output:\n{output}\n'
        'Fix the behaviour; keep the required ids and constraints.')


def gflo_run(task, config, state):
    """Run the factory on TASK; (status, workspace or None, run id)."""
    result = subprocess.run([sys.executable, '-m', 'gflo', '--state', str(state), '--config', str(config), 'run', str(task)],
                            capture_output=True, text=True, cwd=REPO, timeout=4 * 3600)
    found = re.search(r'^Run: (\S+)$', result.stdout, re.M)
    if not found:
        return 'error', None, (result.stdout + result.stderr)[-1500:]
    run_id = found.group(1)
    sys.path.insert(0, str(REPO))
    from gflo.runner import Factory
    status = Factory(state, None, None).status(run_id).get('status')
    return status, Path(state) / run_id / 'workspace', run_id


def release_files(workspace, out):
    """Copy the workspace's shippable files (ship.ALLOWED types, no hidden paths) into OUT."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for path in sorted(Path(workspace).rglob('*')):
        relative = path.relative_to(workspace)
        if path.is_file() and not path.is_symlink() and not any(p.startswith('.') for p in relative.parts) \
                and path.suffix.lower() in ship.ALLOWED:
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    return out


def build(name, task_dir, tests, config, state, rounds, stage_only, remote=None, runner=gflo_run):
    task_dir = Path(task_dir)
    remote = remote or ship.DockerRemote()
    base = json.loads((task_dir / 'task.json').read_text())
    # A web app's tests/ holds browser or JS tests; without this the sandbox would run Python's unittest on it and
    # fail with "no tests ran" (date app, round 1). The task's own checks are the project's test command.
    base.setdefault('test_command', list(base['checks'][0]) if base.get('checks') else None)
    if base['test_command'] is None:
        base.pop('test_command')
    objective = base['objective']
    log = task_dir / 'rounds.jsonl'
    for number in range(1, rounds + 1):
        task = dict(base, objective=objective)
        current = task_dir / f'task-round{number}.json'
        current.write_text(json.dumps(task, indent=1) + '\n')
        status, workspace, run_id = runner(current, config, state)
        entry = {'round': number, 'run': run_id, 'factory_status': status}
        if status != 'accepted':
            entry['result'] = 'not accepted by the factory'
            log.open('a').write(json.dumps(entry) + '\n')
            continue  # a fresh run of the same objective
        release = release_files(workspace, task_dir / 'release')
        try:
            result = ship.ship(name, release, tests, remote, stage_only=stage_only)
        except ship.ShipError as error:
            entry['result'] = 'ship failed'
            log.open('a').write(json.dumps(entry) + '\n')
            objective = base['objective'] + NOTE.format(round=number, output=str(error)[-2500:])
            continue
        entry.update(result=result['status'], url=result.get('url'))
        log.open('a').write(json.dumps(entry) + '\n')
        return result
    raise SystemExit(f'{name}: no shippable version after {rounds} rounds; see {log}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name')
    parser.add_argument('task_dir')
    parser.add_argument('tests')
    parser.add_argument('--config', required=True)
    parser.add_argument('--state', default=str(Path.home() / 'gflo-apps' / 'runs'))
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--stage-only', action='store_true')
    args = parser.parse_args()
    print(json.dumps(build(args.name, args.task_dir, Path(args.tests), Path(args.config), Path(args.state), args.rounds,
                           args.stage_only), indent=1))


if __name__ == '__main__':
    main()
