"""Freeze selected Harbor tasks and two skill bundles once, then run each model separately.

From the repo root on the rig, with two directories each containing demo/SKILL.md:
  python3 -m ops.skilllab.replay freeze ~/skills-lab/replays/edit1 ~/skills-lab/suites/skill2env-lite-net ~/skills-lab/lists/search24-search.txt old new
  python3 -m ops.skilllab.replay run ~/skills-lab/replays/edit1 qwen4-35b

For hosted Claude use --hosted and a Claude model id. Set SKILLS_GATEWAY to an
Anthropic Messages gateway reachable from Pi and SKILLS_GATEWAY_TOKEN to a
short-lived, model-scoped, budget-limited gateway token. Never use a provider
secret in a task container. Only run data approved for the hosted provider.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile

from . import lab

HERE = Path(__file__).parent
ARMS = ('before', 'after')


def digest(root):
    h = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError(f'unsupported link {path}')
        content = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        h.update(json.dumps([str(path.relative_to(root)), path.stat().st_mode, content]).encode())
    return h.hexdigest()


def freeze(root, suite, tasks, before, after, k):
    names = tasks.read_text().splitlines()
    if (k < 1 or not names or len(set(names)) != len(names)
            or any(not re.fullmatch(r'[\w-][\w.-]*', t) for t in names)):
        raise ValueError('need unique task names and positive repeats')
    root.mkdir(mode=0o700, parents=True)
    for name in names:
        shutil.copytree(suite/name, root/'suite'/name, symlinks=True)
    for arm, source in zip(ARMS, (before, after)):
        if not list(source.glob('*/SKILL.md')) or root.resolve().is_relative_to(source.resolve()):
            raise ValueError('expected a separate parent directory of skill folders')
        shutil.copytree(source, root/arm, symlinks=True)
    (root/'tasks').write_text(''.join(t+'\n' for t in names))
    manifest = dict(tasks=names, k=k, hashes={d: digest(root/d) for d in ('suite', *ARMS)})
    (root/'manifest.json').write_text(json.dumps(manifest, indent=2))


def verify(root, manifest):
    if (root/'tasks').read_text().splitlines() != manifest['tasks'] or any(
            digest(root/d) != expected for d, expected in manifest['hashes'].items()):
        raise ValueError('frozen inputs changed')


def summarize(rows, manifest):
    changes = {}
    for task in manifest['tasks']:
        means = []
        keys = None
        for arm in ARMS:
            samples = [r for r in rows if r['arm'] == arm and r['task'].split('/')[-1] == task]
            if len(samples) != manifest['k'] or len({r['trial'] for r in samples}) != len(samples):
                raise ValueError(f'incomplete repeats for {arm} on {task}')
            for row in samples:
                keys = keys or row['dims'].keys()
                if (row.get('exception') or row.get('reward_valid') is False or not keys
                        or row['dims'].keys() != keys or row['score'] is None):
                    raise ValueError(f'invalid or inconsistent rewards on {task}')
            means.append({key: statistics.fmean(r['dims'][key] for r in samples) for key in keys})
        changes[task] = {key: round(means[1][key]-means[0][key], 5) for key in sorted(keys)}
    if len(rows) != len(manifest['tasks']) * manifest['k'] * 2:
        raise ValueError('unexpected trials')
    return dict(changes=changes, comparison=lab.compare(rows, 'after', 'before'))


def run(root, model, hosted=False):
    if not re.fullmatch(r'[\w-][\w.-]*', model):
        raise ValueError('invalid model')
    manifest = json.loads((root/'manifest.json').read_text())
    out = root/(('hosted-' if hosted else 'local-') + model)
    verify(root, manifest)
    out = Path(tempfile.mkdtemp(prefix=out.name+'-', dir=root))  # isolate retries
    rows = []
    for arm in ARMS:
        dest = out/arm
        cmd = ['bash', HERE/'cell.sh', '--arm', arm, '--out', dest, '--tasks', root/'tasks',
               '--skills', root/arm, '--suite', root/'suite', '--model', model, '--k', str(manifest['k'])]
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL,
                       env=dict(os.environ, SKILLS_HOSTED=str(int(hosted))))
        verify(root, manifest)
        rows.extend(json.loads(line) for line in (dest/'rows.jsonl').read_text().splitlines())
    result = dict(model=model, hosted=hosted, **manifest, **summarize(rows, manifest))
    tmp = out/'result.tmp'
    tmp.write_text(json.dumps(result, indent=2))
    tmp.replace(out/'comparison.json')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True)
    freeze_parser = sub.add_parser('freeze')
    for arg in ('root', 'suite', 'tasks', *ARMS):
        freeze_parser.add_argument(arg, type=Path)
    freeze_parser.add_argument('--k', type=int, default=3)
    freeze_parser.set_defaults(action=freeze)
    runner = sub.add_parser('run')
    runner.add_argument('root', type=Path)
    runner.add_argument('model')
    runner.add_argument('--hosted', action='store_true')
    runner.set_defaults(action=run)
    args = vars(parser.parse_args())
    result = args.pop('action')(**args)
    if result:
        print(json.dumps(result, indent=2))
