"""Untrusted side of a lab check run (unit 09, guard ladder L1); `check.sh` is the trusted side around it.

  runner.py LAB_GIT PATCH PLAYBOOK HOST OVERLAY_DIR KEY_DIR    # in the gflo-lab-runner container; prints JSON

Treats the factory's patch as arbitrary code. The guard does not depend on this file: check runs log in as the
unprivileged `gflo-check` account with become disabled (no sudo, no outbound connections on the host), from a
container whose only network route is the target's SSH port, holding only that account's key and a placeholder
vault (`checkvault.py`). This file refuses early what a person should review instead (gate.py on the diff, then
`structural` on the applied result), applies the patch to a fresh clone of the committed base, lays the placeholder
vault over it and runs `ansible-playbook --check --diff`.

Statuses: checked, refused, does-not-apply. `check.sh` adds unreachable and guard-breach from its fingerprints.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ops.lab import gate

TIMEOUT = 1800
OUTPUT_LIMIT = 20000
CHECK_USER = 'gflo-check'
SSH_ALIAS = 'lab-ssh'
# Loop keywords that are plain data; every other `with_<lookup>` runs a lookup on the controller.
DATA_LOOPS = {'with_items', 'with_list', 'with_dict', 'with_together', 'with_nested', 'with_sequence',
              'with_subelements', 'with_indexed_items', 'with_flattened', 'with_random_choice'}
RISKY_KEYS = {'connection', 'delegate_to', 'local_action', 'delegate_facts', 'module_defaults', 'environment',
              'strategy', 'become_method', 'become_exe', 'vars_prompt'}
RISKY_MODULES = re.compile(r'^((ansible\.(builtin|legacy)\.)?(raw|script|expect)|.*\.(raw|script|expect))$')
RISKY_TEXT = re.compile(r'\b(lookup|query|q)\s*\(|__|\bansible_(connection|host|port|user|ssh|become|python)')
EXTRA_PROTECTED = [(r'(^|/)collections/', 'collections (run on the controller)'),
                   (r'(^|/)roles/[^/]+/(meta|handlers)/', 'role meta or handlers')]


def run_command(argv, cwd, timeout):
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {timeout} s'
    return done.returncode, done.stdout + done.stderr


def git(clone, *args, **kwargs):
    return subprocess.run(['git', *args], cwd=clone, capture_output=True, check=True, **kwargs).stdout


def walk(node, where, refusals):
    if isinstance(node, dict):
        for key, value in node.items():
            name = str(key)
            if name == 'check_mode' and value is not True:
                refusals.append(f'{where}: check_mode other than true')
            elif name in RISKY_KEYS or RISKY_MODULES.match(name):
                refusals.append(f'{where}: {name}')
            elif name.startswith('with_') and name not in DATA_LOOPS:
                refusals.append(f'{where}: {name} (a controller lookup)')
            elif RISKY_TEXT.search(name):
                refusals.append(f'{where}: key {name}')
            walk(value, where, refusals)
    elif isinstance(node, list):
        for item in node:
            walk(item, where, refusals)
    elif isinstance(node, str) and RISKY_TEXT.search(node):
        refusals.append(f'{where}: {RISKY_TEXT.search(node).group(0)} in a value')


def structural(clone):
    """Refusals judged on the applied result: git's own file list, file modes, parsed YAML of every changed file."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor('!', lambda loader, suffix, node: None)  # !vault, !unsafe: judged as absent

    git(clone, 'add', '-A')
    refusals = []
    raw = git(clone, 'diff', '--cached', '--no-renames', '--raw', '--numstat', '-z', 'HEAD').decode()
    fields = raw.split('\0')
    changed, i = [], 0
    while i < len(fields) - 1:
        field = fields[i]
        if field.startswith(':'):
            modes = field.split()
            changed.append(fields[i + 1])
            if '120000' in modes[:2] or '160000' in modes[:2]:
                refusals.append(f'{fields[i + 1]}: symlink or submodule')
            i += 2
        elif re.match(r'^(-|\d+)\t(-|\d+)\t', field):
            if field.startswith('-\t-\t'):
                refusals.append(f'{field.split(chr(9), 2)[2]}: binary file')
            i += 1
        else:
            i += 1
    for path in dict.fromkeys(changed):
        for pattern, what in gate.PROTECTED + EXTRA_PROTECTED:
            if re.search(pattern, path, re.I):
                refusals.append(f'{path}: protected path ({what})')
                break
        file = clone / path
        if not file.is_file():
            continue
        text = file.read_text(errors='replace')
        if path.endswith(('.yml', '.yaml')):
            try:
                for document in yaml.load_all(text, Loader=Loader):
                    walk(document, path, refusals)
            except yaml.YAMLError as error:
                refusals.append(f'{path}: not valid YAML ({str(error).splitlines()[0]})')
        elif RISKY_TEXT.search(text):
            refusals.append(f'{path}: {RISKY_TEXT.search(text).group(0)} in a template or file')
    return list(dict.fromkeys(refusals))


def playbook_refusal(ansible_dir, playbook):
    path = (ansible_dir / playbook).resolve()
    if not path.is_relative_to(ansible_dir.resolve()) or path.suffix not in ('.yml', '.yaml'):
        return f'{playbook}: playbook must be a .yml file inside the ansible directory'
    if not path.is_file():
        return f'{playbook}: no such playbook'
    for pattern, what in gate.PROTECTED:
        if re.search(pattern, 'ansible/' + str(path.relative_to(ansible_dir.resolve())), re.I):
            return f'{playbook}: protected path ({what})'
    return None


def check(lab, patch, playbook, host, overlay, keys, run=run_command, timeout=TIMEOUT, inspect=structural):
    refusals = gate.check(patch)
    if refusals:
        return {'status': 'refused', 'refusals': refusals}
    work = Path(tempfile.mkdtemp(prefix='gflo-lab-'))
    try:
        clone = work / 'lab'
        subprocess.run(['git', 'clone', '-q', '--no-hardlinks', str(lab), str(clone)], check=True, capture_output=True)
        applied = subprocess.run(['git', 'apply', '--whitespace=nowarn', '-'], cwd=clone, input=patch, text=True,
                                 capture_output=True)
        if applied.returncode:
            return {'status': 'does-not-apply', 'output': applied.stderr[-OUTPUT_LIMIT:]}
        refusals = inspect(clone)
        ansible_dir = clone / 'ansible'
        refusal = playbook_refusal(ansible_dir, playbook)
        if refusals or refusal:
            return {'status': 'refused', 'refusals': refusals + ([refusal] if refusal else [])}
        if overlay and Path(overlay).is_dir():
            shutil.copytree(overlay, ansible_dir, dirs_exist_ok=True)
        keys = Path(keys)
        overrides = {  # extra vars outrank everything a patch can set, play keywords included
            "ansible_user": CHECK_USER, "ansible_become": False, "ansible_host": SSH_ALIAS, "ansible_port": 22,
            "ansible_ssh_private_key_file": str(keys / "id"),
            "ansible_ssh_common_args": f"-o UserKnownHostsFile={keys / 'known_hosts'} -o StrictHostKeyChecking=yes "
                                       "-o IdentitiesOnly=yes -o ControlPath=none"}
        argv = ["ansible-playbook", playbook, "-i", "inventory/hosts.ini", "--limit", host, "--check", "--diff",
                "-e", json.dumps(overrides)]
        code, output = run(argv, str(ansible_dir), timeout)
        return {'status': 'checked', 'exit': code, 'output': output[-OUTPUT_LIMIT:]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    lab, patch_file, playbook, host, overlay, keys = sys.argv[1:7]
    print(json.dumps(check(Path(lab), Path(patch_file).read_text(), playbook, host, overlay, keys), indent=1))


if __name__ == '__main__':
    main()
