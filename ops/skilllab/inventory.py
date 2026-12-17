"""Verify a cached skills directory against a pinned Git commit without loading skill code."""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


def inventory(repo, revision, root):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Expected full Git commit ID')
    git = ['git', '--no-replace-objects', '-C', repo]
    if subprocess.check_output([*git, 'cat-file', '-t', revision]).strip() != b'commit':
        raise ValueError('Expected a commit')
    listing = subprocess.check_output([*git, 'ls-tree', '-rz', revision + ':skills'])
    expected = {}
    for record in listing.rstrip(b'\0').split(b'\0'):
        metadata, name = record.split(b'\t', 1)
        mode, kind, oid = metadata.decode().split()
        if mode not in ('100644', '100755') or kind != 'blob':
            raise ValueError('Only regular skill files are supported')
        expected[name.decode()] = (mode, oid)

    names = sorted({path.split('/')[0] for path in expected})
    if not names or any(f'{name}/SKILL.md' not in expected for name in names):
        raise ValueError('Missing sibling manifest')
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Expected a skills directory')
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Unexpected symlink')
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        if name not in expected or not path.is_file():
            raise ValueError(f'Unexpected file {name}')
        data = path.read_bytes()
        oid = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
        mode = '100755' if path.stat().st_mode & 0o100 else '100644'
        if (mode, oid) != expected[name]:
            raise ValueError(f'Changed file {name}')
        files[name] = [mode, hashlib.sha256(data).hexdigest()]
    if files.keys() != expected.keys():
        raise ValueError(f'Missing files {sorted(expected.keys() - files.keys())}')
    fingerprint = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return dict(revision=revision, skills=names, files=files, fingerprint=fingerprint)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path)
    parser.add_argument('revision')
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    print(json.dumps(inventory(args.repo, args.revision, args.root), sort_keys=True, indent=2))
