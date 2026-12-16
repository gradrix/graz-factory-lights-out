"""One disposable successor, pipelined behind a Pi atom's check."""
import json
from pathlib import Path
import shutil
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from .queue import git, integration, merge, inputs, stretch_budget


def independent(a, b):
    if any(not isinstance(x, dict) or x.get('update_tests') or not x.get('files')
           or not x.get('test_path') for x in (a, b)):
        return False
    for atom in (a, b):
        if not isinstance(atom['files'], list) or not isinstance(atom.get('read', []), list):
            return False
        for path in [*atom['files'], *atom.get('read', []), atom['test_path']]:
            if not isinstance(path, str) or not path or Path(path).is_absolute() or '..' in Path(path).parts:
                return False
    if not isinstance(b.get('handoff', {}), dict) or b.get('handoff', {}).get('upstream'):
        return False
    def scope(atom):
        writes = {*atom['files'], atom['test_path']}
        return writes, writes.union(atom.get('read', []))
    aw, ar = scope(a)
    bw, br = scope(b)
    return not any(Path(x) == Path(y) or Path(x) in Path(y).parents or Path(y) in Path(x).parents
                   for writes, reads in ((aw, br), (bw, ar)) for x in writes for y in reads)


def prepare(folder, clone, following, steps, done, build):
    """Build the successor against a private copy of the precise candidate."""
    repo = integration(clone, folder, git(clone,'rev-parse','HEAD'))
    provisional = dict(run='preview', patch=folder/'candidate.patch')
    if not merge(repo, dict(id='preview', objective='temporary candidate'), provisional):
        raise ValueError('candidate does not apply')
    base = git(repo, 'rev-parse', 'HEAD^{tree}')
    task = folder/'task'
    stats = build(repo, following['objective'], task, atom=following['atom'], speculative=True)
    file = task/'task.json'
    data = json.loads(file.read_text())
    data['inputs'] = inputs(repo, steps, done, following)
    file.write_text(json.dumps(data, indent=1))
    return base, git(repo,'rev-parse','HEAD^{tree}'), stats


def execute(command, stdout):
    return subprocess.Popen(command, stdout=stdout, stderr=subprocess.STDOUT, text=True)


def stop(proc):
    if proc is not None and proc.poll() is None:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def pair(folder, clone, following, steps, done, build, command, make_run):
    """Start CPU preparation during check. Only call Pi once its predecessor finished coding."""
    folder.mkdir()
    second = first = future = None
    info = dict(next=following['id'], status='no preview')
    revoked = folder/'revoked'
    with (folder/'first.log').open('w') as front, (folder/'second.log').open('w') as back, \
            ThreadPoolExecutor(max_workers=1) as cpu:
        try:
            first = execute([*command,'--overlap','--preview-dir',str(folder)], front)
            while first.poll() is None:
                if revoked.exists():
                    stop(second)
                    break
                if future is None and (folder/'candidate.patch').exists():
                    info.update(status='preparing', prepared_at=time.time())
                    future = cpu.submit(prepare, folder, clone, following, steps, done, build)
                if future and future.done() and not second and (folder/'ready').exists():
                    if future.exception() is not None:
                        break
                    info.update(status='running', started_at=time.time())
                    second = execute([*make_run(folder/'task'),'--overlap'], back)
                time.sleep(.025)
            first.wait()
            info['verified_at'] = time.time()
            if first.returncode or revoked.exists():
                info['status'] = 'discarded'
                stop(second)
            elif second:
                second.wait()
        finally:
            stop(first)
            stop(second)
    prepared = None
    if future and not first.returncode and not revoked.exists():
        if future.exception() is None:
            prepared = future.result()
        else:
            info['status'] = 'preparation failed'
    log = (folder/'first.log').read_text()
    next_log = (folder/'second.log').read_text() if second else None
    if next_log and 'Run: ' not in next_log:
        next_log = None
    return log, (folder, prepared, next_log, info)


def promote(preview, clone, step, directory, steps, done, config):
    """Reuse only an exact tree match. No acceptance or dependency checks are skipped."""
    folder, prepared, log, info = preview
    if prepared is None or prepared[0] != git(clone,'rev-parse','HEAD^{tree}'):
        return None
    task = folder/'task'
    data = json.loads((task/'task.json').read_text())
    if data['inputs'] != inputs(clone, steps, done, step):
        return None
    path = step['atom']['test_path']
    target = clone/path
    if target.exists() or target.resolve() != target or not target.is_relative_to(clone):
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    old = git(clone,'rev-parse','HEAD')
    try:
        target.write_bytes((folder/'integration'/path).read_bytes())
        git(clone,'add','--',path)
        if git(clone,'write-tree') != prepared[1]:
            git(clone,'reset','-q','--hard',old)
            return None
        git(clone,'-c','user.name=gflo','-c','user.email=gflo@local','commit','-qm',
            'atom test: '+step['atom']['id'])
        stretch_budget(config, prepared[2])
        data['repo'] = str(clone)
        (task/'task.json').write_text(json.dumps(data,indent=1))
        task.rename(directory)
    except BaseException:
        git(clone,'reset','-q','--hard',old)
        target.unlink(missing_ok=True)
        raise
    info['status'] = 'used run' if log else 'used preparation'
    return log or None
