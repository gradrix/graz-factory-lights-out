#!/usr/bin/env python3
"""Watch skill sources and rerun the bench when a watched skill set changes (skills lab, unit 31).

    upstream.py check [--lab ~/skills-lab] [--force]     at most once per `every_s` (upstream.json) unless --force
    upstream.py show                                     the state: sources, watched arms, events

Sources and watched skill sets: upstream.json. For each source the remote HEAD is read (git ls-remote); a new commit
is snapshotted under LAB/upstream/<source>/<commit>/. A watched set whose text changed (hash of its files, agents/
stubs, LICENSE and SOURCE.md left out) becomes an arm LAB/variants/<arm>~<commit7>/ and a regression experiment
`up-<arm>-<commit7>` in the bench lane: the new version on the bench experiment's tasks, beside the version before it
and no skill, both reused from earlier cells, so only the new version costs GPU time. At first sight the baseline is
our pinned copy (`pinned`, an arms.json arm); for `each` sources (our own published skills) it is the version found.
State and events: LAB/upstream/state.json (shown on the lab view's home page).
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS = HERE.parent
LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))
IGNORE = {'agents', 'LICENSE', 'SOURCE.md', '.git', '__pycache__'}
sys.path.insert(0, str(HERE))
import labplan  # noqa: E402


def tree_hash(dirs):
    """Content of a set of skill directories, by skill name and relative path."""
    h = hashlib.sha256()
    for d in sorted(dirs, key=lambda p: p.name):
        for p in sorted(Path(d).rglob('*')):
            rel = p.relative_to(d)
            if not p.is_file() or any(part in IGNORE for part in rel.parts):
                continue
            h.update(json.dumps([d.name, str(rel)]).encode())
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def _git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=300).stdout


def remote_head(url):
    return _git('ls-remote', url, 'HEAD').split()[0]


def fetch(url, sha, dest):
    """A snapshot of the repository at sha (no history), once."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=dest.parent))
    _git('init', '-q', cwd=tmp)
    _git('fetch', '-q', '--depth', '1', url, sha, cwd=tmp)
    _git('checkout', '-q', 'FETCH_HEAD', cwd=tmp)
    shutil.rmtree(tmp / '.git')
    tmp.rename(dest)
    return dest


def watches(source, snap):
    if 'each' in source:
        root = snap / source['each']
        return [{'arm': f'own-{d.name}', 'paths': [f'{source["each"]}/{d.name}']}
                for d in sorted(root.glob('*')) if (d / 'SKILL.md').exists()] if root.is_dir() else []
    return source.get('watch', [])


def queue(lab, bench, variant, vdir, previous):
    """The regression experiment of a new version; None when the bench experiment does not exist yet."""
    path = lab / 'experiments' / f'{bench["base"]}.json'
    if not path.exists():
        return None
    base = json.loads(path.read_text())
    name = f'up-{variant.replace("~", "-")}'
    x = {'name': name, 'arms': [variant], 'n': base['n'], 'k': base['k'], 'stage': 'search',
         'lane': bench.get('lane', base.get('lane', '')), 'priority': bench.get('priority', 0),
         'skills': {variant: str(vdir)}, 'upstream': True, 'research_only': True, 'requires_fingerprint': True,
         'lists': {s: labplan.tasks_file(lab, base, s) for s in ('search', 'heldout')},
         'reuse': {f'{s}:none': str(labplan.cell_of(lab, base, s, 'none')) for s in ('search', 'heldout')}}
    for key in ('model', 'suite', 'heldout_is_replication'):
        if key in base:
            x[key] = base[key]
    if previous:
        x['arms'].append(previous['arm'])
        if previous.get('experiment') and (lab / 'experiments' / f"{previous['experiment']}.json").exists():  # an earlier upstream version: its own cell and text
            x['reuse'][f'search:{previous["arm"]}'] = str(labplan.cell_dir(lab, previous['experiment'], 'search', previous['arm']))
            x['skills'][previous['arm']] = str(lab / 'variants' / previous['arm'])
        elif (lab / 'variants' / previous['arm']).is_dir():
            x['skills'][previous['arm']] = str(lab / 'variants' / previous['arm'])
        else:  # our pinned copy: its cell in the bench experiment (run there if it has not run yet)
            x['reuse'][f'search:{previous["arm"]}'] = str(labplan.cell_of(lab, base, 'search', previous['arm']))
    labplan.save(lab, x)
    return name


def check(lab=None, config=None, now=None, force=False, head=remote_head, fetch_=fetch):
    lab = Path(lab or LAB)
    config = config or json.loads((HERE / 'upstream.json').read_text())
    arms_json = json.loads((HERE / 'arms.json').read_text())['arms']
    state_path = lab / 'upstream' / 'state.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {'sources': {}, 'arms': {}, 'events': []}
    now = now or time.time()
    if not force and now - state.get('checked', 0) < config.get('every_s', 21600):
        return state
    state['checked'] = now
    for source in config['sources']:
        s = state['sources'].setdefault(source['name'], {})
        s['url'] = source['url']
        try:
            sha = head(source['url'])
        except (OSError, subprocess.SubprocessError, IndexError) as exc:
            s['error'] = str(exc)[:200]
            continue
        s.update(head=sha, error=None, checked=now)
        if s.get('seen') == sha:
            continue
        try:
            snap = fetch_(source['url'], sha, lab / 'upstream' / source['name'] / sha[:12])
        except (OSError, subprocess.SubprocessError) as exc:
            s['error'] = str(exc)[:200]
            continue
        for w in watches(source, snap):
            dirs = [snap / p for p in w['paths'] if (snap / p / 'SKILL.md').exists()]
            if not dirs or any(not d.resolve().is_relative_to(snap.resolve()) or d.is_symlink()
                               or any(p.is_symlink() for p in d.rglob('*')) for d in dirs):
                continue
            digest = tree_hash(dirs)
            a = state['arms'].setdefault(w['arm'], {'source': source['name']})
            initial = False
            if 'hash' not in a:
                pinned = w.get('pinned')
                if pinned and pinned in arms_json:
                    a.update(hash=tree_hash([OPS / d for d in arms_json[pinned]]), arm=pinned, commit='pinned')
                else:
                    initial = True
            if a.get('hash') == digest:
                continue
            variant = f'{w["arm"]}~{sha[:7]}'
            vdir = lab / 'variants' / variant
            if not vdir.exists():
                vdir.mkdir(parents=True)
                for d in dirs:
                    shutil.copytree(d, vdir / d.name, ignore=shutil.ignore_patterns(*IGNORE))
            if initial:
                a.update(hash=digest, arm=variant, commit=sha, since=now)
                continue
            previous = {'arm': a['arm'], 'experiment': a.get('experiment')} if a.get('arm') else None
            experiment = queue(lab, config['bench'], variant, vdir, previous)
            state['events'].append({'at': now, 'source': source['name'], 'arm': w['arm'], 'commit': sha,
                                    'variant': variant, 'previous': a.get('arm'), 'previous_commit': a.get('commit'), 'experiment': experiment})
            a.update(hash=digest, arm=variant, commit=sha, experiment=experiment, since=now)
        s['seen'] = sha
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(state_path)
    return state


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--lab', default=str(LAB))
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('check')
    c.add_argument('--force', action='store_true')
    sub.add_parser('show')
    a = p.parse_args(argv)
    if a.command == 'check':
        root = Path(a.lab)
        root.mkdir(parents=True, exist_ok=True)
        with (root / '.upstream.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = check(root, force=a.force)
    else:
        path = Path(a.lab) / 'upstream' / 'state.json'
        state = json.loads(path.read_text()) if path.exists() else {}
    print(json.dumps(state, indent=1))


if __name__ == '__main__':
    main()
