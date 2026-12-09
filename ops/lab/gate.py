"""Patch gate for factory changes to home-lab (unit 09, guard ladder L1): refuse what `--check` cannot contain.

  gate.py < PATCH        # prints one refusal per line; exit 1 when any

`ansible-playbook --check` is the L1 guard only for changes that respect check mode. A model-written change could
add a task that runs for real anyway (`check_mode: false`, `raw`, `script`, `expect`), run code on the controller,
which holds the vault password and the SSH key (`delegate_to: localhost`, lookups such as pipe, file, env, url,
plugins and modules in the repository), or redirect the connection (`ansible_connection`, interpreter overrides).
The gate refuses added or changed lines that do any of that, and any change to protected paths (inventory,
ansible.cfg, vault files, hooks, scripts, CI, plugin and library code, collection requirements). Lines the patch
leaves unchanged are not judged: home-lab already uses `check_mode: false` for read-only lookups.
"""
import re
import sys

PROTECTED = [
    (r'(^|/)ansible\.cfg$', 'ansible.cfg'),
    (r'(^|/)inventory/', 'inventory'),
    (r'vault|secret', 'vault or secrets file'),
    (r'(^|/)\.githooks/', 'git hooks'),
    (r'^scripts/', 'scripts'),
    (r'^\.github/|\.gitlab-ci', 'CI'),
    (r'(^|/)\w*_plugins/|(^|/)library/|(^|/)module_utils/', 'plugin or module code (runs on the controller)'),
    (r'(^|/)requirements\.ya?ml$', 'collection requirements'),
]
LINES = [
    (r'^\s*check_mode\s*:\s*(false|no|False|off)\b', 'adds check_mode: false (runs for real under --check)'),
    (r'^\s*-?\s*(ansible\.(builtin|legacy)\.)?(raw|script|expect)\s*:', 'adds a module that ignores check mode'),
    (r'^\s*-?\s*(delegate_to|local_action)\s*:\s*["\']?(localhost|127\.0\.0\.1)?', 'delegates the task (delegate_to/local_action can run it on the controller)'),
    (r'\b(lookup|query|q)\s*\(\s*["\'](ansible\.builtin\.)?(pipe|file|fileglob|env|password|url|lines|first_found|config)["\']',
     'reads or runs on the controller (lookup)'),
    (r'^\s*-?\s*(ansible_connection|ansible_\w*python_interpreter|ansible_ssh_\w+|ansible_host|ansible_become_\w+)\s*:',
     'changes the connection (ansible_connection, interpreter, ssh, become)'),
]


def files(patch):
    """[(old path, new path, [(new line number, text) of added lines])] of a unified git diff."""
    found, current, number = [], None, 0
    for line in patch.splitlines():
        header = re.match(r'^diff --git a/(\S+) b/(\S+)$', line)
        if header:
            current = [header.group(1), header.group(2), []]
            found.append(current)
            continue
        if current is None:
            continue
        if line.startswith('rename from '):
            current[0] = line[len('rename from '):]
        elif line.startswith('rename to '):
            current[1] = line[len('rename to '):]
        hunk = re.match(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@', line)
        if hunk:
            number = int(hunk.group(1))
        elif line.startswith('+') and not line.startswith('+++'):
            current[2].append((number, line[1:]))
            number += 1
        elif line.startswith(' '):
            number += 1
    return found


def check(patch):
    refusals = []
    for old, new, added in files(patch):
        for path in dict.fromkeys((old, new)):
            for pattern, what in PROTECTED:
                if re.search(pattern, path, re.I):
                    refusals.append(f'{path}: protected path ({what})')
                    break
        for number, text in added:
            for pattern, what in LINES:
                if re.search(pattern, text):
                    refusals.append(f'{new}:{number}: {what}')
                    break
    return list(dict.fromkeys(refusals))


def main():
    refusals = check(sys.stdin.read())
    print('\n'.join(refusals) or 'gate: pass')
    sys.exit(1 if refusals else 0)


if __name__ == '__main__':
    main()
