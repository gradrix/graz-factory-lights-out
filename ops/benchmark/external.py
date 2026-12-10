"""Score an external agent's patches on the coder suite exactly as the factory's own runs are scored (rig).

    external.py score BENCH OUT MODEL PATCHES --harness NAME [--source gflo]

An external baseline (for example Codex CLI with a hosted model, ops/benchmark/codex_arm.sh) works on acer and leaves
PATCHES/<commit>/r<k>/{patch.diff,meta.json}. For each one this script applies the patch to the task's base snapshot,
runs the task's visible acceptance checks in the task environment (the factory's accept/reject: `factory_status`), then
scores the tree against the hidden tests with ops/delivery/tasks.py score_tree. Rows go to OUT/r<k>/coder/MODEL/none/
results.jsonl in the rolebench row format, so `standings.py coder ... --items` compares them with the local models.

meta.json: {"status": "done" | "timeout" | "error", "exit_code": int, "elapsed_s": float, ...}. "error" (the harness or
the provider failed: quota, network) is unscored and asked again; "timeout" and an empty patch are the model's fault; a
patch that does not apply to the task base is a harness bug (unscored, flagged).
No reviewer runs on an external patch: `factory_status` is the visible checks only, while a local row must also pass the
factory's review within its attempts. Compare both ways: `standings.py coder ... --metric hidden` scores the hidden
tests alone.
Only sources the owner allowed for hosted models are accepted (ALLOWED_SOURCES): gflo (public), and the user's private
repositories since 2026-12-10 ("this repo is created by OpenAI and Claude already, so who cares"; decision 006).
Secrets never: codex_arm.sh refuses a snapshot holding secret-looking files.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo.environment import EnvironmentStore  # noqa: E402
from gflo.sandbox import Sandbox  # noqa: E402
from ops.delivery.tasks import score_tree  # noqa: E402

ALLOWED_SOURCES = ('gflo', 'home-lab')  # 'home-lab': the manifest's label for small/tasks-rc (running-coach, private; allowed 2026-12-10)


def group_of(bench, source):
    manifest = json.loads((Path(bench) / 'manifest.json').read_text())
    for group in manifest['small']:
        if group.get('source') == source:
            return group
    raise SystemExit(f'no small group with source {source}')


def accept(store, task_dir, tree):
    """The factory's visible acceptance on TREE: the task's checks in its frozen environment, offline."""
    task = json.loads((task_dir / 'task.json').read_text())
    environment = (task_dir / 'environment.txt').read_text().strip()
    sandbox = Sandbox()
    sandbox.bind(EnvironmentStore(store).resolve(environment))
    # As the runner does when it creates a run (gflo/runner.py): freeze the base snapshot's dependency manifests, so the
    # checks refuse a patch that changes or adds one, and accept the manifests the environment was built from.
    from gflo.prepare import validate_project
    task['environment_inputs'] = validate_project(EnvironmentStore(store), sandbox.environment.profile, task_dir / 'repo')
    try:
        return sandbox.verify(tree, task, task_dir / task['acceptance'])['passed']
    finally:
        sandbox.cleanup(tree)


def score_one(bench, group, store, commit, run_dir, name):
    """One rolebench row for PATCHES/<commit>/r<k> (RUN_DIR)."""
    meta = json.loads((run_dir / 'meta.json').read_text())
    row = {'commit': commit, 'arm': 'external', 'exit_code': meta.get('exit_code'), 'elapsed_s': meta.get('elapsed_s'),
           'harness_status': meta.get('status')}
    for key in ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_tokens'):
        if key in meta:
            row[key] = meta[key]
    if meta.get('status') not in ('done', 'timeout'):
        return dict(row, scored=False, error=str(meta.get('error', meta.get('status')))[:300])
    tasks, mined = Path(bench) / group['tasks'], Path(bench) / group['mined']
    task_dir = tasks / commit
    patch = run_dir / 'patch.diff'
    with tempfile.TemporaryDirectory(prefix='gflo-external-') as tmp:
        tree = Path(tmp) / 'tree'
        shutil.copytree(task_dir / 'repo', tree, symlinks=True)
        applied = True
        if patch.exists() and patch.stat().st_size:
            applied = subprocess.run(['git', 'apply', '--binary', '--whitespace=nowarn', str(patch.resolve())], cwd=tree,
                                     capture_output=True).returncode == 0
        if not applied:  # the harness produced a patch its own base does not take: a harness bug, not the model's answer
            return dict(row, scored=False, patch_applied=False, error='patch does not apply to the task base')
        changed = patch.exists() and patch.stat().st_size > 0
        status = 'accepted' if meta['status'] == 'done' and changed and accept(store, task_dir, tree) else 'rejected'
        value = score_tree(mined, tasks, store, commit, tree, name, status, 1)
    return dict(row, scored=True, patch_applied=applied, **value)  # value carries run=NAME


def claim(out, model, harness, count):
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'identity.json'
    identity = {'code': 'external', 'image': harness, 'base': {'harness': harness}, 'models': {model: {'harness': harness}},
                'inputs': {'coder_count': count}}
    if path.exists() and json.loads(path.read_text()) != identity:
        raise SystemExit(f'{out} holds results of another harness or suite; use a new OUT')
    path.write_text(json.dumps(identity, indent=1) + '\n')


def score(bench, out, model, patches, harness, source='gflo'):
    if source not in ALLOWED_SOURCES:
        raise SystemExit(f'{source} is not allowed for hosted models; allowed: {", ".join(ALLOWED_SOURCES)}')
    group = group_of(bench, source)
    store = Path(bench) / 'envs'
    written = 0
    for commit in group['commits']:
        for run_dir in sorted((Path(patches) / commit).glob('r*')):
            repeat = Path(out) / run_dir.name
            claim(repeat, model, harness, len(group['commits']))
            cell = repeat / 'coder' / model / 'none'
            cell.mkdir(parents=True, exist_ok=True)
            (cell / 'config.json').write_text(json.dumps({'harness': harness, 'model': model}, indent=1) + '\n')
            results = cell / 'results.jsonl'
            done = {json.loads(line)['commit'] for line in results.read_text().splitlines() if line.strip()
                    and json.loads(line).get('scored')} if results.exists() else set()
            if commit in done:
                continue
            row = score_one(bench, group, store, commit, run_dir, f'external-{model}-{run_dir.name}')
            with results.open('a') as stream:
                stream.write(json.dumps(row) + '\n')
            written += 1
            print(f"{commit} {run_dir.name} scored={row['scored']} hidden_pass={row.get('hidden_pass')} "
                  f"status={row.get('factory_status')}", flush=True)
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    one = sub.add_parser('score')
    one.add_argument('bench')
    one.add_argument('out')
    one.add_argument('model')
    one.add_argument('patches')
    one.add_argument('--harness', required=True)
    one.add_argument('--source', default='gflo')
    args = parser.parse_args()
    score(args.bench, Path(args.out), args.model, args.patches, args.harness, args.source)


if __name__ == '__main__':
    main()
