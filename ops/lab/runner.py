"""Check runner for factory changes to home-lab (unit 09, guard ladder L1).

  runner.py LAB_DIR PATCH PLAYBOOK HOST VAULT_PASS_FILE    # prints a JSON result; exit 0 only when checked

The only path by which a model-written home-lab change reaches `ansible-playbook`: the patch passes the gate
(`gate.py`), applies to a fresh clone of the lab repository (never the user's checkout), and runs with `--check
--diff` on one host. The host is fingerprinted before and after (`proof/fingerprint.sh`); a difference is a guard
breach: the check run changed the host, and the factory must stop using L1 until it is understood. The model gets
the result as text; it never gets a shell here.

Statuses: checked, refused (gate or playbook path), does-not-apply, unreachable (fingerprint failed), guard-breach.
"""
import difflib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ops.lab import gate

FINGERPRINT = (Path(__file__).parent / 'proof' / 'fingerprint.sh').read_text()
TIMEOUT = 1800
OUTPUT_LIMIT = 20000


def run_command(argv, cwd, timeout):
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {timeout} s'
    return done.returncode, done.stdout + done.stderr


def playbook_refusal(ansible_dir, playbook):
    path = (ansible_dir / playbook).resolve()
    if not path.is_relative_to(ansible_dir.resolve()) or path.suffix not in ('.yml', '.yaml'):
        return f'{playbook}: playbook must be a .yml file inside the ansible directory'
    if not path.is_file():
        return f'{playbook}: no such playbook'
    for pattern, what in gate.PROTECTED:
        if gate.re.search(pattern, 'ansible/' + str(path.relative_to(ansible_dir.resolve())), gate.re.I):
            return f'{playbook}: protected path ({what})'
    return None


def check(lab, patch, playbook, host, vault, run=run_command, timeout=TIMEOUT):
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
        ansible_dir = clone / 'ansible'
        refusal = playbook_refusal(ansible_dir, playbook)
        if refusal:
            return {'status': 'refused', 'refusals': [refusal]}
        common = ['-i', 'inventory/hosts.ini', '--vault-password-file', str(Path(vault).resolve())]
        fingerprint = ['ansible', host, *common, '-b', '-m', 'ansible.builtin.shell', '-a', FINGERPRINT, '-o']
        code, before = run(fingerprint, str(ansible_dir), timeout)
        if code:
            return {'status': 'unreachable', 'output': before[-OUTPUT_LIMIT:]}
        code, output = run(['ansible-playbook', playbook, *common, '--limit', host, '--check', '--diff'],
                           str(ansible_dir), timeout)
        after_code, after = run(fingerprint, str(ansible_dir), timeout)
        if after_code or after != before:
            changed = ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), 'before', 'after'))
            return {'status': 'guard-breach', 'exit': code, 'output': output[-OUTPUT_LIMIT:],
                    'fingerprint_diff': changed[-OUTPUT_LIMIT:] or after[-OUTPUT_LIMIT:]}
        return {'status': 'checked', 'exit': code, 'output': output[-OUTPUT_LIMIT:]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    lab, patch_file, playbook, host, vault = sys.argv[1:6]
    result = check(Path(lab), Path(patch_file).read_text(), playbook, host, vault)
    print(json.dumps(result, indent=1))
    sys.exit(0 if result['status'] == 'checked' else 1)


if __name__ == '__main__':
    main()
