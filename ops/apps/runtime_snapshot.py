#!/usr/bin/env python3
"""Owner-side inventory projection; run in a trusted container with PyYAML.

CATALOG_PATH=/run/gflo/catalog.json is the consumer mount. Version 1 contains
source {commit,dirty}, hosts {name,groups,addresses,source}, services
{id,name,host,method,url,repo_path,sources,state}, and warnings {code,source}.
A declaration is not deployment/health evidence. Missing measurements stay unknown.
Only projected metadata leaves the source checkout. No Ansible evaluation occurs.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile

import yaml


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor('!vault', lambda loader, node: None)
IDENT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')


def name(value):
    return value if isinstance(value, str) and IDENT.fullmatch(value) else None


def address(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]+', value):
        return None
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        return value if name(value) else None


def snapshot(repo):
    repo = Path(repo).resolve()
    base = repo / 'ansible'
    if not base.is_dir():
        base = repo
    warnings = []

    def rel(path):
        return str(path.relative_to(repo))

    def read(path):
        # Never follow private-source symlinks or parse vaulted documents.
        try:
            path.resolve().relative_to(repo)
            if path.is_symlink():
                raise ValueError()
            raw = path.read_text()
            if raw.startswith('$ANSIBLE_VAULT;'):
                return None
            return yaml.load(raw, Loader=Loader)
        except (OSError, ValueError, yaml.YAMLError):
            warnings.append({'code': 'unreadable_or_dynamic_source', 'source': rel(path)})
            return None

    inventory = base / 'inventory/hosts.ini'
    groups, children, hosts = {}, {}, {}
    section, kind = 'ungrouped', ''
    for line in inventory.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line.startswith('['):
            section, _, kind = line.strip('[]').partition(':')
            continue
        if kind == 'vars':
            continue
        fields = shlex.split(line, comments=True)
        if not fields:
            continue
        if kind == 'children':
            children.setdefault(section, set()).add(fields[0])
            continue
        host = name(fields[0])
        if not host:
            warnings.append({'code': 'unsupported_inventory_host', 'source': rel(inventory)})
            continue
        groups.setdefault(section, set()).add(host)
        entry = hosts.setdefault(host, {'name': host, 'groups': [], 'addresses': [host], 'source': rel(inventory)})
        for field in fields[1:]:
            key, _, value = field.partition('=')
            if key == 'ansible_host' and address(value):
                entry['addresses'].append(value)
    for _ in range(len(children) + 1):
        for group, subs in children.items():
            groups.setdefault(group, set()).update(h for sub in subs for h in groups.get(sub, set()))
    groups['all'] = set(hosts)
    for host, entry in hosts.items():
        entry['groups'] = sorted(g for g, members in groups.items() if host in members)

    services = {}

    def add(app, host, method, source, url=None, state='declared'):
        app = name(app)
        if not app:
            warnings.append({'code': 'dynamic_service_name', 'source': source})
            return
        if host not in hosts:
            host, state = None, 'ambiguous'
        key = (host or 'unknown', app, method)
        row = services.setdefault(key, {'id': ':'.join(key), 'name': app, 'host': host,
            'method': method, 'url': url, 'repo_path': source, 'sources': [], 'state': state})
        row['sources'] = sorted(set(row['sources'] + [source]))
        if url:
            row['url'] = url

    files = sorted(set((base / 'host_vars').rglob('*.yml')) | set((base / 'group_vars').rglob('*.yml')))
    for path in files:
        data = read(path)
        if not isinstance(data, dict):
            continue
        owner = path.stem if path.parent.name == 'host_vars' else path.parent.name
        if owner in hosts:
            for key in ('ansible_host', 'tailscale_ipv4'):
                if address(data.get(key)):
                    hosts[owner]['addresses'].append(data[key])
        for key in ('caddy_mesh_apps', 'caddy_mesh_apps_static', 'factory_services'):
            apps = data.get(key, [])
            if not isinstance(apps, list):
                # Known concatenation is covered by its two explicit lists.
                if not (key == 'caddy_mesh_apps' and 'caddy_mesh_apps_static' in data):
                    warnings.append({'code': 'dynamic_app_list', 'source': rel(path)})
                continue
            for app in apps:
                if not isinstance(app, dict):
                    warnings.append({'code': 'invalid_app_declaration', 'source': rel(path)})
                    continue
                host = app.get('host')
                upstream = app.get('upstream', '')
                if host is None and isinstance(upstream, str):
                    if '{{ tailscale_ipv4 }}' in upstream and owner in hosts:
                        host = owner
                    else:
                        match = re.search(r"hostvars\[['\"]([^'\"]+)['\"]\]", upstream)
                        host = match[1] if match else None
                        if host is None:
                            target = upstream.split(':')[0]
                            host = next((h for h, row in hosts.items() if target in row['addresses']), None)
                app_name = name(app.get('name'))
                url = f'https://{app_name}.ts.vpn.lmgx.site' if app_name else None
                add(app_name, host, 'unknown', rel(path), url, 'declared' if host else 'ambiguous')

    def selected(pattern):
        if not isinstance(pattern, str) or '{{' in pattern:
            return set()
        parts = re.split(r'[:,]', pattern)
        result = set()
        for part in parts:
            if part.startswith('!'):
                result -= groups.get(part[1:], {part[1:]} & hosts.keys())
            elif part.startswith('&'):
                result &= groups.get(part[1:], {part[1:]} & hosts.keys())
            else:
                result |= groups.get(part, {part} & hosts.keys())
        return result

    def tasks(items, targets, app, source, seen):
        if not isinstance(items, list):
            return
        for task in items:
            if not isinstance(task, dict):
                continue
            for block in ('block', 'rescue', 'always'):
                tasks(task.get(block), targets, app, source, seen)
            for module, args in task.items():
                short = module.split('.')[-1]
                method = None
                item_name = app
                if short in ('docker_compose', 'docker_compose_v2'):
                    method = 'compose'
                elif short == 'docker_stack':
                    method = 'swarm'
                    if isinstance(args, dict):
                        item_name = name(args.get('name')) or app
                elif short in ('systemd', 'systemd_service', 'service') and isinstance(args, dict):
                    unit = args.get('name', '')
                    if name(unit):
                        method, item_name = 'systemd', unit
                    elif unit:
                        warnings.append({'code': 'dynamic_unit_name', 'source': rel(source)})
                elif short in ('shell', 'command'):
                    command = args if isinstance(args, str) else (args.get('cmd', '') if isinstance(args, dict) else '')
                    if re.search(r'\bdocker\s+stack\s+deploy\b', command):
                        method = 'swarm'
                    elif re.search(r'\bdocker\s+compose\b.*\bup\b', command):
                        method = 'compose'
                elif short in ('import_tasks', 'include_tasks') and isinstance(args, str) and '{{' not in args:
                    child = source.parent / args
                    if child not in seen and child.is_file():
                        tasks(read(child), targets, app, child, seen | {child})
                if method:
                    for target in targets:
                        add(item_name, target, method, rel(source))

    playbooks = sorted(set(base.glob('*.yml')) | set((base / 'playbooks').glob('*.yml')))
    for path in playbooks:
        data = read(path)
        if not isinstance(data, list):
            continue
        for play in data:
            if not isinstance(play, dict) or 'hosts' not in play:
                continue
            targets = selected(play['hosts'])
            if not targets:
                warnings.append({'code': 'unresolved_play_hosts', 'source': rel(path)})
            for key in ('pre_tasks', 'tasks', 'post_tasks'):
                tasks(play.get(key), targets, path.stem, path, {path})
            for role in play.get('roles', []):
                role = role.get('role') if isinstance(role, dict) else role
                if not name(role):
                    warnings.append({'code': 'dynamic_role', 'source': rel(path)})
                    continue
                source = base / 'roles' / role / 'tasks/main.yml'
                if source.is_file():
                    tasks(read(source), targets, role, source, {source})
                else:
                    warnings.append({'code': 'missing_role_tasks', 'source': rel(path)})

    for host in hosts.values():
        host['addresses'] = sorted(set(host['addresses']))
        if not any(row['host'] == host['name'] for row in services.values()):
            warnings.append({'code': 'host_without_service', 'source': host['source']})
    def git(*args):
        if not (repo / '.git').exists():
            return None  # externally prepared archives need no Git executable or parent-repository discovery
        run = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
        return run.stdout.strip() if run.returncode == 0 else None
    commit = git('rev-parse', 'HEAD')
    return {'schema_version': 1, 'source': {'commit': commit, 'dirty': bool(git('status', '--porcelain')) if commit else None},
            'hosts': [hosts[h] for h in sorted(hosts)],
            'services': [services[k] for k in sorted(services)],
            'warnings': sorted([dict(pair) for pair in {tuple(sorted(w.items())) for w in warnings}], key=lambda w: (w['source'], w['code']))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--working-tree', action='store_true', help='explicitly inspect uncommitted declarations')
    parser.add_argument('--source-commit', help='pinned commit for an externally prepared git archive')
    args = parser.parse_args()
    if args.source_commit:
        if not re.fullmatch(r'[0-9a-f]{40,64}', args.source_commit):
            parser.error('--source-commit must be a full Git object ID')
        if args.working_tree:
            parser.error('--source-commit cannot certify --working-tree')
        data = snapshot(args.repo)
        data['source'] = {'commit': args.source_commit, 'dirty': False}
    elif args.working_tree:
        data = snapshot(args.repo)
    else:
        # Default is immutable committed HEAD, not another agent's active tree.
        commit = subprocess.check_output(['git', '-C', str(args.repo), 'rev-parse', 'HEAD'], text=True).strip()
        with tempfile.TemporaryDirectory() as temporary_tree:
            archive = Path(temporary_tree) / 'source.tar'
            with archive.open('wb') as stream:
                subprocess.run(['git', '-C', str(args.repo), 'archive', commit], stdout=stream, check=True)
            tree = Path(temporary_tree) / 'tree'
            tree.mkdir()
            with tarfile.open(archive) as source:
                source.extractall(tree, filter='data')
            data = snapshot(tree)
            data['source'] = {'commit': commit, 'dirty': False}
    # Replace atomically so periodic controller refresh never exposes partial JSON.
    temporary = args.out.with_name(args.out.name + '.tmp')
    with temporary.open('w') as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write('\n')
    temporary.chmod(0o644)  # sanitized metadata; the explicitly granted unprivileged runtime must read it
    temporary.replace(args.out)


if __name__ == '__main__':
    main()
