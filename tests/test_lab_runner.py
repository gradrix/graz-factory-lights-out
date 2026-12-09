"""Lab check runner (unit 09). Structural and placeholder-vault tests need PyYAML: they skip under `make check` and
run in the runner image: docker run --rm -v $PWD:/g:ro -w /g -e PYTHONPATH=/g gflo-lab-runner \
python -m unittest tests.test_lab_runner"""
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.lab import checkvault, runner

HAS_YAML = importlib.util.find_spec('yaml') is not None
ENV = {'PATH': '/usr/bin:/bin:/usr/local/bin', 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
       'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t', 'HOME': '/tmp'}


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout


class FakeAnsible:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, cwd, timeout):
        self.calls.append((argv, cwd, {p.relative_to(cwd).as_posix(): p.read_text() for p in Path(cwd).rglob('*.yml')}))
        return 0, 'TASK [x]\nchanged: [node-2]\n'


class Lab:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp())
        self.repo = self.dir / 'home-lab'
        tasks = self.repo / 'ansible' / 'roles' / 'x' / 'tasks'
        tasks.mkdir(parents=True)
        (self.repo / 'ansible' / 'site.yml').write_text('- hosts: all\n  become: true\n  roles: [x]\n')
        (tasks / 'main.yml').write_text('- name: a\n  ansible.builtin.debug: {msg: a}\n')
        (self.repo / 'ansible' / 'lookups.yml').write_text(
            "- hosts: all\n  tasks:\n    - name: read-only lookup\n      ansible.builtin.command: tailscale debug prefs\n"
            "      check_mode: false\n")
        git('init', '-q', '-b', 'main', cwd=self.repo)
        git('add', '.', cwd=self.repo)
        git('commit', '-qm', 'seed', cwd=self.repo)

    def diff(self, path, content):
        """A git diff that sets path to content (None deletes it)."""
        file = self.repo / path
        before = file.read_text() if file.exists() else None
        file.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            file.unlink()
        else:
            file.write_text(content)
        git('add', '-A', cwd=self.repo)
        patch = git('diff', '--cached', '--binary', cwd=self.repo)
        git('reset', '-q', '--hard', cwd=self.repo)
        if before is None and file.exists():
            file.unlink()
        return patch

    def task(self, body):
        return self.diff('ansible/roles/x/tasks/main.yml', '- name: a\n  ansible.builtin.debug: {msg: a}\n' + body)


@unittest.skipUnless(shutil.which('git'), 'needs git')
class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.overlay = self.lab.dir / 'overlay'
        (self.overlay / 'group_vars' / 'all').mkdir(parents=True)
        (self.overlay / 'group_vars' / 'all' / 'vault.yml').write_text('vault_x: gflo-placeholder\n')

    def tearDown(self):
        shutil.rmtree(self.lab.dir)

    def check(self, patch, playbook='site.yml', inspect=lambda clone: []):
        fake = FakeAnsible()
        result = runner.check(self.lab.repo, patch, playbook, 'node-2', self.overlay, '/keys', run=fake, inspect=inspect)
        return result, fake

    def test_the_check_runs_as_the_unprivileged_account_through_the_forwarder_on_a_fresh_clone(self):
        result, fake = self.check(self.lab.task('- name: b\n  ansible.builtin.debug: {msg: b}\n'))
        self.assertEqual(result['status'], 'checked', result)
        argv, cwd, files = fake.calls[0]
        extra = json.loads(argv[argv.index('-e') + 1])
        self.assertTrue({'--check', '--diff'} <= set(argv))
        self.assertEqual(argv[argv.index('--limit') + 1], 'node-2')
        self.assertEqual({k: extra[k] for k in ('ansible_user', 'ansible_become', 'ansible_host', 'ansible_ssh_private_key_file')},
                         {'ansible_user': 'gflo-check', 'ansible_become': False, 'ansible_host': 'lab-ssh',
                          'ansible_ssh_private_key_file': '/keys/id'})
        self.assertNotIn('--vault-password-file', argv)
        self.assertIn('StrictHostKeyChecking=yes', extra['ansible_ssh_common_args'])
        self.assertEqual(files['group_vars/all/vault.yml'], 'vault_x: gflo-placeholder\n')  # placeholder laid over
        self.assertIn('msg: b', files['roles/x/tasks/main.yml'])
        self.assertFalse(Path(cwd).exists())
        self.assertNotIn('msg: b', (self.lab.repo / 'ansible' / 'roles' / 'x' / 'tasks' / 'main.yml').read_text())

    def test_gate_refusals_and_patches_that_do_not_apply_never_reach_ansible(self):
        result, fake = self.check(self.lab.task('- name: b\n  check_mode: false\n'))
        self.assertEqual(result['status'], 'refused')
        bad = self.lab.task('- name: b\n').replace('msg: a', 'msg: zzz')
        result2, fake2 = self.check(bad)
        self.assertEqual(result2['status'], 'does-not-apply')
        self.assertEqual(fake.calls + fake2.calls, [])

    def test_playbooks_outside_the_ansible_directory_or_missing_are_refused(self):
        for playbook in ('../x.yml', '/etc/passwd', 'missing.yml', 'inventory/hosts.ini'):
            with self.subTest(playbook=playbook):
                result, fake = self.check(self.lab.task('# c\n'), playbook=playbook)
                self.assertEqual(result['status'], 'refused')
                self.assertEqual(fake.calls, [])


@unittest.skipUnless(HAS_YAML and shutil.which('git'), 'needs PyYAML (runner image) and git')
class StructuralTests(unittest.TestCase):
    """Bypasses from qa-7fb5d50, judged on the applied result."""

    def setUp(self):
        self.lab = Lab()

    def tearDown(self):
        shutil.rmtree(self.lab.dir)

    def refusals(self, patch):
        result, fake = runner.check(self.lab.repo, patch, 'site.yml', 'node-2', None, '/keys', run=FakeAnsible()), None
        return result

    def assertRefused(self, patch):
        result = self.refusals(patch)
        self.assertEqual(result['status'], 'refused', result)
        return result['refusals']

    def test_every_spelling_of_check_mode_false_is_refused(self):
        for body in ('- {name: b, copy: {dest: /x, content: x}, check_mode: false}\n',
                     '- name: b\n  check_mode: "{{ false }}"\n', '- name: b\n  check_mode: 0\n',
                     '- name: b\n  check_mode: FALSE\n', '- check_mode: false\n  name: b\n',
                     '- name: b\n  "check_mode": no\n', '- name: b\n  x: &f false\n  check_mode: *f\n',
                     '- name: b\n  check_mode:\n    false\n', '- name: b\n  check_mode: !!bool "false"\n'):
            with self.subTest(body=body):
                self.assertRefused(self.lab.task(body))

    def test_editing_a_file_that_already_has_check_mode_false_is_refused(self):
        changed = self.lab.diff('ansible/lookups.yml', (self.lab.repo / 'ansible' / 'lookups.yml').read_text().replace(
            'tailscale debug prefs', 'tailscale set --ssh'))
        self.assertIn('check_mode other than true', ' '.join(self.assertRefused(changed)))

    def test_controller_code_and_connection_changes_are_refused(self):
        for body in ('- name: b\n  debug: {msg: x}\n  with_lines: cat /etc/passwd\n',
                     "- name: b\n  debug: {msg: \"{{ lookup('template', 'x.j2') }}\"}\n",
                     "- name: b\n  debug: {msg: \"{{ cycler.__init__.__globals__.os.popen('id').read() }}\"}\n",
                     '- name: b\n  connection: local\n  debug: {msg: x}\n',
                     '- name: b\n  vars: {ansible_connection: local}\n  debug: {msg: x}\n',
                     '- name: b\n  local_action: {module: copy, dest: /x}\n',
                     '- name: b\n  action: {module: ansible.builtin.raw, args: id}\n  raw: id\n',
                     '- name: b\n  ansible.legacy.script: x.sh\n', '- name: b\n  environment: {PATH: /x}\n'):
            with self.subTest(body=body):
                self.assertRefused(self.lab.task(body))

    def test_templates_with_code_collections_binaries_symlinks_and_secrets_files_are_refused(self):
        cases = [self.lab.diff('ansible/roles/x/templates/a.j2', "{{ lookup('pipe', 'id') }}\n"),
                 self.lab.diff('ansible/roles/x/templates/b.j2', '{{ x.__class__ }}\n'),
                 self.lab.diff('ansible/collections/ansible_collections/a/b/plugins/lookup/x.py', 'x = 1\n'),
                 self.lab.diff('ansible/roles/x/meta/main.yml', 'dependencies: []\n'),
                 self.lab.diff('ansible/vars/immich_secrets.yml', 'a: b\n')]
        binary = self.lab.repo / 'ansible' / 'files' / 'blob'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'\x00\x01\x02' * 10)
        git('add', '-A', cwd=self.lab.repo)
        cases.append(git('diff', '--cached', '--binary', cwd=self.lab.repo))
        git('reset', '-q', '--hard', cwd=self.lab.repo)
        binary.unlink(missing_ok=True)
        (self.lab.repo / 'ansible' / 'link.yml').symlink_to('/etc/passwd')
        git('add', '-A', cwd=self.lab.repo)
        cases.append(git('diff', '--cached', cwd=self.lab.repo))
        git('reset', '-q', '--hard', cwd=self.lab.repo)
        (self.lab.repo / 'ansible' / 'link.yml').unlink(missing_ok=True)
        for patch in cases:
            with self.subTest(patch=patch[:80]):
                self.assertRefused(patch)

    def test_a_diff_without_a_git_header_is_still_judged_on_what_it_applies(self):
        plain = self.lab.task('- name: b\n  check_mode: false\n')
        plain = '\n'.join(line for line in plain.splitlines() if not line.startswith(('diff --git', 'index '))) + '\n'
        self.assertRefused(plain)

    def test_an_ordinary_change_passes(self):
        result = self.refusals(self.lab.task('- name: b\n  ansible.builtin.template: {src: a.j2, dest: /etc/a}\n'
                                             '  loop: "{{ items }}"\n  with_items: [1]\n  notify: restart\n'))
        self.assertEqual(result['status'], 'checked', result)


@unittest.skipUnless(HAS_YAML, 'needs PyYAML (runner image)')
class CheckVaultTests(unittest.TestCase):
    def test_vault_files_and_inline_values_become_placeholders_with_the_same_names(self):
        root = Path(tempfile.mkdtemp())
        try:
            src, out = root / 'ansible', root / 'out'
            (src / 'group_vars' / 'all').mkdir(parents=True)
            (src / 'group_vars' / 'all' / 'vault.yml').write_text('$ANSIBLE_VAULT;1.1;AES256\n3132\n')
            (src / 'vars').mkdir()
            (src / 'vars' / 'inline.yml').write_text(
                'outer:\n  token: !vault |\n    $ANSIBLE_VAULT;1.1;AES256\n    6162\n    6364\n  port: 8080\nname: x\n')
            (src / 'plain.yml').write_text('a: 1\n')
            plaintext = 'vault_db_password: hunter2\nnested: {key: s3cret, port: 5432, enabled: true}\nlist: [a, b]\n'
            written = checkvault.build(src, lambda data: plaintext, out)
            self.assertEqual(sorted(written), ['group_vars/all/vault.yml', 'vars/inline.yml'])
            vault = (out / 'group_vars' / 'all' / 'vault.yml').read_text()
            self.assertNotIn('hunter2', vault)
            self.assertNotIn('s3cret', vault)
            import yaml
            self.assertEqual(yaml.safe_load(vault), {'vault_db_password': 'gflo-placeholder',
                             'nested': {'key': 'gflo-placeholder', 'port': 5432, 'enabled': True},
                             'list': ['gflo-placeholder', 'gflo-placeholder']})
            self.assertEqual(yaml.safe_load((out / 'vars' / 'inline.yml').read_text()),
                             {'outer': {'token': 'gflo-placeholder', 'port': 8080}, 'name': 'x'})
        finally:
            shutil.rmtree(root)


if __name__ == '__main__':
    unittest.main()
