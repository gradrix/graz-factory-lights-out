"""Owner-supplied runtime grants, outside generated repositories and build sandboxes.

A grant binds one repository to a private env file, a restricted Docker network,
and read-only data mounts. It contains paths, never credential values. New builds
and staging do not receive the grant; retained release specs preserve its paths
for rollback. The owner manages immutable/versioned credential files.
"""
import json
import os
import re
from pathlib import Path, PurePosixPath


def private_file(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError('runtime policy and env paths must be existing absolute regular files, never symlinks')
    stat = path.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError('runtime policy and env files must be private to the executing owner (mode 600)')
    return str(path)


def load(path, repo):
    path = Path(path)
    if not path.exists():
        return None
    private_file(path)
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('repo') != repo:
        raise ValueError('runtime grant belongs to a different repository')
    name = data.get('name')
    if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,29}', name):
        raise ValueError('runtime service name must be a short lowercase name')
    network = data.get('network')
    if not isinstance(network, str) or not re.fullmatch(r'gflo-[a-z0-9-]{1,60}', network):
        raise ValueError('a restricted owner-managed gflo- Docker network is required for runtime grants')
    result = {'repo': repo, 'name': name, 'network': network}
    if data.get('env_file'):
        result['env_file'] = private_file(data['env_file'])
        keys = [line.partition('=')[0] for line in Path(result['env_file']).read_text().splitlines()
                if line.strip() and not line.startswith('#')]
        if not all(re.fullmatch(r'[A-Z][A-Z0-9_]{0,80}', key) for key in keys):
            raise ValueError('runtime env file requires upper-case KEY=value assignments')
        result['protected_env'] = keys  # keys only; secret values never enter the receipt
    mounts = data.get('mounts', [])
    if not isinstance(mounts, list) or len(mounts) > 8:
        raise ValueError('runtime mounts must be a list of at most 8 read-only files/directories')
    result['mounts'] = []
    for mount in mounts:
        if not isinstance(mount, dict):
            raise ValueError('invalid runtime mount')
        source, target = Path(mount.get('source', '')), PurePosixPath(mount.get('target', ''))
        if not source.is_absolute() or source.is_symlink() or not source.exists() or ',' in str(source):
            raise ValueError('runtime source must be an existing absolute non-symlink path')
        if (str(target) != '/run/gflo' and not str(target).startswith('/run/gflo/')) or '..' in target.parts or ',' in str(target):
            raise ValueError('runtime targets must be below /run/gflo/, never code or system paths')
        result['mounts'].append({'source': str(source), 'target': str(target)})
    return result


def arguments(policy):
    if not policy:
        return []
    args = ['--network', policy['network']]
    if policy.get('env_file'):
        args += ['--env-file', policy['env_file']]
    for mount in policy.get('mounts', []):
        args += ['--mount', f'type=bind,src={mount["source"]},dst={mount["target"]},readonly']
    return args
