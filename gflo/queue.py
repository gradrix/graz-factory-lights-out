"""Change queue (roadmap phase 4): run a feature as ordered change tasks on an integration branch (usage: README).

The controller clones the repository into OUT/integration (with no remote, so nothing can be pushed back), builds
each step's task from the integration branch's current head with `gflo task init` acceptance, runs it as an ordinary
`gflo run` subprocess, and commits the accepted patch onto the branch. Each step starts from the previous accepted
state, so its acceptance (no new suite failures, review) ran on exactly the tree that gets committed. A step that
ends without acceptance stops the queue; a run that could not start or was interrupted is retried by the next
invocation. The source repository is only read.
"""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .overnight import FINAL, outcome

BRANCH = 'gflo/queue'
MANIFEST = re.compile(r'pyproject\.toml|uv\.lock|(requirements|constraints)[^/]*\.txt')  # prepare.manifest_names


def git(repo, *args, **kwargs):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True, **kwargs).stdout.strip()


def load(spec):
    spec = json.loads(Path(spec).read_text())
    steps = spec.get('steps') or []
    if not steps or not all(isinstance(step, dict) and str(step.get('objective', '')).strip() for step in steps):
        raise ValueError('The queue needs "steps": a list of {"id", "objective"} in dependency order')
    ids = [str(step.get('id') or index + 1) for index, step in enumerate(steps)]
    if len(set(ids)) != len(ids) or not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name) for name in ids):
        raise ValueError('Step ids must be unique and use only letters, digits, ".", "_" and "-"')
    return spec, [dict(step, id=name) for name, step in zip(ids, steps)]


def fingerprint(spec, steps):
    """What a running queue may not change: its steps and how their tests run."""
    pinned = [[step['id'], step['objective']] for step in steps], spec.get('pytest_args', 'tests'), spec.get('env', [])
    return hashlib.sha256(json.dumps(pinned).encode()).hexdigest()


def integration(repo, out, base):
    """OUT/integration: a clone of REPO with BRANCH at BASE (created once) and no remote."""
    clone = out / 'integration'
    if not (clone / '.git').exists():
        shutil.rmtree(clone, ignore_errors=True)
        subprocess.run(['git', 'clone', '-q', '--no-hardlinks', str(repo), str(clone)], check=True, capture_output=True)
        git(clone, 'checkout', '-q', '-B', BRANCH, base)
        git(clone, 'remote', 'remove', 'origin')
    return clone


def merge(clone, step, result):
    """Commit RESULT's accepted patch for STEP on the branch; returns the commit, or a final refusal in RESULT."""
    marker = f'(run {result["run"]})'
    if marker in git(clone, 'log', '-1', '--format=%s'):
        return git(clone, 'rev-parse', 'HEAD')  # committed before an interruption, not yet recorded
    git(clone, 'reset', '-q', '--hard')  # discard a half-applied patch from an interruption
    patch = Path(result['patch'])
    if patch.read_bytes().strip():
        applied = subprocess.run(['git', '-C', str(clone), 'apply', '--index', '--binary', str(patch)], capture_output=True, text=True)
        if applied.returncode:
            result.update(status='not integrated', detail=('git apply failed: ' + applied.stderr.strip())[:300])
            return None
    manifests = [name for name in git(clone, 'diff', '--cached', '--name-only').splitlines() if MANIFEST.fullmatch(name)]
    if manifests:
        git(clone, 'reset', '-q', '--hard')
        result.update(status='not integrated', detail=f'changes dependency manifests ({", ".join(manifests)}); a queue runs in one '
                      'prepared environment, so make this change by hand and start a new queue from it')
        return None
    git(clone, '-c', 'user.name=gflo', '-c', 'user.email=gflo@local', 'commit', '-q', '--allow-empty',
        '-F', '-', input=f'gflo queue step {step["id"]} {marker}\n\n' + step['objective'].strip() + '\n')
    return git(clone, 'rev-parse', 'HEAD')


def stretch_budget(config, built):
    """The request's time follows the repository's suite: SUITE_RUNS runs of the base suite this step just measured,
    up to STRETCH_CAP (gflo/budget.py). Without a budget or a measurement nothing changes."""
    seconds = (built or {}).get('base_seconds') if isinstance(built, dict) else None
    if not seconds or not Path(config).is_file():
        return
    from .budget import SUITE_RUNS, STRETCH_CAP, Budget
    budget = Budget.from_config(json.loads(Path(config).read_text()))
    if budget:
        budget.stretch(min(SUITE_RUNS * seconds, STRETCH_CAP))


def run_queue(spec_path, out, *, state, config, environment_store, environment=None, build_task=None, command=None,
              status=None, overlap=False):
    """Run the queue in SPEC_PATH; returns {"report": OUT/report.md, "committed": steps on the branch, "steps": total}."""
    spec, steps = load(spec_path)
    repo = (Path(spec_path).parent / spec['repo']).resolve()
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    queue_path = out / 'queue.json'
    if queue_path.exists():
        queue = json.loads(queue_path.read_text())
        if queue['repo'] != str(repo):
            raise ValueError(f'{queue_path} belongs to another repository: {queue["repo"]}')
    else:
        if git(repo, 'status', '--porcelain'):
            raise ValueError('Repository must be clean; commit the intended base first')
        queue = {'repo': str(repo), 'base': git(repo, 'rev-parse', 'HEAD'), 'steps': fingerprint(spec, steps), 'done': {}}
    if queue.get('steps') != fingerprint(spec, steps):
        raise ValueError(f'The steps or test settings in {spec_path} changed since this queue started; use a new --out directory')
    if any(step.get('atom') for step in steps):
        contract = hashlib.sha256(json.dumps([s.get('atom') for s in steps], sort_keys=True).encode()).hexdigest()
        if queue.setdefault('atom_contract', contract) != contract:
            raise ValueError('Atom definition changed during queue')
    clone = integration(repo, out, queue['base'])
    pending = [done for done in queue['done'].values() if done.get('status') == 'accepted' and not done.get('commit')]
    if git(clone, 'status', '--porcelain', '--untracked-files=no') and not pending:
        raise ValueError(f'{clone} has uncommitted changes; the controller owns this clone')
    command = command or [sys.executable, '-m', 'gflo']
    report = out / 'report.md'
    def make_run(folder):
        return [*command, '--state', str(state), '--config', str(config), 'run', str(folder / 'task.json'),
                '--environment-store', str(environment_store)] + (['--environment', environment] if environment else [])
    from . import lookahead
    import tempfile
    preview = None
    temporary = tempfile.TemporaryDirectory(prefix='ahead-',dir=out) if overlap else None
    try:
        for index, step in enumerate(steps):
            done = queue['done'].get(step['id'], {})
            if done.get('status') == 'accepted' and not done.get('commit'):  # interrupted while integrating
                done['commit'] = merge(clone, step, done)
                queue_path.write_text(json.dumps(queue, indent=1) + '\n')
            if done.get('commit'):
                continue
            if done.get('status') in FINAL | {'not integrated'}:
                break  # ended without acceptance: later steps depend on it
            directory = out / 'steps' / step['id']
            log = None
            if preview:
                info = preview[3]
                if info['next'] == step['id'] and not directory.exists():
                    log = lookahead.promote(preview, clone, step, directory, steps, queue['done'], config)
                if info['status'] in ('preparing','running'):
                    info['status'] = 'discarded'
                preview = None
            if not (directory / 'task.json').exists():
                shutil.rmtree(directory, ignore_errors=True)
                directory.parent.mkdir(parents=True, exist_ok=True)
                try:
                    built = (build_task(clone, step['objective'], directory, atom=step['atom']) if step.get('atom')
                             else build_task(clone, step['objective'], directory))
                    stretch_budget(config, built)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    if step.get('atom') and git(clone, 'log', '-1', '--format=%s') == f'atom test: {step["atom"]["id"]}':
                        git(clone, 'reset', '-q', '--hard', 'HEAD~1')
                    if step.get('atom') and 'passes before any change' in str(error):  # the behaviour exists already
                        queue['done'][step['id']] = {'status': 'already satisfied', 'detail': str(error)[:300],
                                                     'commit': git(clone, 'rev-parse', 'HEAD')}
                        queue_path.write_text(json.dumps(queue, indent=1) + '\n')
                        shutil.rmtree(directory, ignore_errors=True)
                        continue
                    shutil.rmtree(directory, ignore_errors=True)
                    queue['done'][step['id']] = {'status': 'not built', 'detail': str(error)[:300]}
                    break
            if step.get("atom"):
                task_path = directory/"task.json"
                task = json.loads(task_path.read_text())
                incoming = inputs(clone, steps, queue["done"], step)
                if "inputs" in task and task["inputs"] != incoming:
                    raise ValueError("Atom inputs changed on resume")
                if "inputs" not in task:
                    temp = task_path.with_suffix(".tmp")
                    temp.write_text(json.dumps(dict(task, inputs=incoming), indent=1))
                    temp.replace(task_path)
            following = steps[index+1] if index+1 < len(steps) else None
            if (log is None and overlap and following and following['id'] not in queue['done']
                    and not (out/'steps'/following['id']).exists()
                    and lookahead.independent(step.get('atom'), following.get('atom'))):
                log, preview = lookahead.pair(Path(temporary.name)/str(index), clone, following,
                                              steps, queue['done'], build_task, make_run(directory), make_run)
                queue.setdefault('overlap', {})[step['id']] = preview[3]
            elif log is None:
                completed = subprocess.run(make_run(directory), capture_output=True, text=True)
                log = completed.stdout + completed.stderr
            (directory / 'run.log').write_text(log)
            result = outcome(state, log, status)
            queue['done'][step['id']] = result
            queue_path.write_text(json.dumps(queue, indent=1) + '\n')  # an accepted run is recorded before integration
            if result['status'] == 'accepted':
                result['commit'] = merge(clone, step, result)
                queue_path.write_text(json.dumps(queue, indent=1) + '\n')
            if step.get('atom') and not result.get('commit') and git(clone, 'log', '-1', '--format=%s') == f'atom test: {step["atom"]["id"]}':
                git(clone, 'reset', '-q', '--hard', 'HEAD~1')  # an atom not built leaves no failing test on the branch
            if not result.get('commit'):
                break
        head = git(clone, 'rev-parse', 'HEAD')
        (out / 'feature.patch').write_text(git(clone, 'diff', '--binary', queue['base'], head) + '\n' if head != queue['base'] else '')
    finally:
        if temporary:
            temporary.cleanup()
        queue_path.write_text(json.dumps(queue, indent=1) + '\n')
        report.write_text(queue_report(queue, steps, clone))
    committed = sum(bool(queue['done'].get(step['id'], {}).get('commit')) for step in steps)
    return {'report': str(report), 'committed': committed, 'steps': len(steps)}


def queue_report(queue, steps, clone):
    merged = [step['id'] for step in steps if queue['done'].get(step['id'], {}).get('commit')]
    complete = len(merged) == len(steps)
    lines = [f'# Change queue: {queue["repo"]}', '',
             f'{len(merged)} of {len(steps)} steps accepted and committed on branch `{BRANCH}` of `{clone}`'
             + (' — the feature is complete.' if complete else '.'),
             f'Base commit `{queue["base"][:12]}`. The source repository was not changed. '
             + ('Review `feature.patch` (base to branch head) before applying it.' if merged else ''), '',
             '| Step | Result | Run | Commit |', '|---|---|---|---|']
    for step in steps:
        value = queue['done'].get(step['id'])
        if value is None:
            cells = [step['id'], 'not reached', '—', '—']
        else:
            result = value['status'] + (f', {value["attempts"]} attempts' if value.get('attempts', 1) > 1 else '')
            if value['status'] not in FINAL and value.get('detail'):
                result += f': {value["detail"]}'
            cells = [step['id'], result, value.get('run', '—'), f'`{value["commit"][:12]}`' if value.get('commit') else '—']
        lines.append('| ' + ' | '.join(str(cell).replace('|', '\\|').replace('\n', ' ') for cell in cells) + ' |')
    stopped = [step['id'] for step in steps if queue['done'].get(step['id'], {}).get('status') in (FINAL - {'accepted'}) | {'not integrated'}]
    if stopped:
        lines += ['', f'Step {stopped[0]} ended without acceptance or integration, so the later steps did not run. '
                  'Revise its objective, then remove its entry from queue.json and its directory under steps/ to retry it.']
    return '\n'.join(lines) + '\n'


def inputs(clone, steps, done, current):
    """Publish only integrated source artifacts consumed by this atom, newest producer wins."""
    atom = current['atom']
    wanted = set(atom.get('read', [])) | set(atom.get('files', []))
    artifacts = {}
    for step in reversed(steps[:steps.index(current)]):
        result = done.get(step['id'], {})
        if result.get('status') != 'accepted' or not result.get('commit'):
            continue
        for path in wanted.intersection((step.get("atom") or {}).get("files", [])) - artifacts.keys():
            source = clone/path
            if source.is_file() and source.resolve() == source and source.is_relative_to(clone):
                blob = git(clone, 'rev-parse', '--verify', result['commit'] + ':' + path)
                if git(clone, 'hash-object', '--no-filters', '--', path) != blob:
                    raise ValueError(f'Artifact changed after integration: {path}')
                artifacts[path] = dict(version=1, producer=step['id'], commit=result['commit'], path=path,
                                       sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    return [artifacts[p] for p in sorted(artifacts)]
