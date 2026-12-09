import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.lab import runner

ENV = {'PATH': '/usr/bin:/bin:/usr/local/bin', 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
       'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t', 'HOME': '/tmp'}


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout


class FakeAnsible:
    """Records commands; returns a fixed fingerprint sequence and a check log."""

    def __init__(self, fingerprints=('state-1', 'state-1'), check_rc=0):
        self.calls, self.fingerprints, self.check_rc = [], list(fingerprints), check_rc

    def __call__(self, argv, cwd, timeout):
        self.calls.append((argv, cwd))
        if argv[0] == 'ansible':
            return 0, self.fingerprints.pop(0)
        return self.check_rc, 'TASK [x]\nchanged: [node-2]\nnode-2 : ok=1 changed=1 failed=0\n'


@unittest.skipUnless(shutil.which('git'), 'needs git')
class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.lab = self.dir / 'home-lab'
        (self.lab / 'ansible' / 'roles' / 'x' / 'tasks').mkdir(parents=True)
        (self.lab / 'ansible' / 'site.yml').write_text('- hosts: all\n  roles: [x]\n')
        (self.lab / 'ansible' / 'roles' / 'x' / 'tasks' / 'main.yml').write_text('- name: a\n  ansible.builtin.debug: {msg: a}\n')
        git('init', '-q', '-b', 'main', cwd=self.lab)
        git('add', '.', cwd=self.lab)
        git('commit', '-qm', 'seed', cwd=self.lab)
        self.vault = self.dir / 'vault-pass'
        self.vault.write_text('secret\n')

    def tearDown(self):
        shutil.rmtree(self.dir)

    def patch(self, line):
        path = self.lab / 'ansible' / 'roles' / 'x' / 'tasks' / 'main.yml'
        before = path.read_text()
        path.write_text(before + line)
        diff = git('diff', cwd=self.lab)
        path.write_text(before)
        return diff

    def check(self, patch, playbook='site.yml', ansible=None):
        return runner.check(self.lab, patch, playbook, 'node-2', self.vault, run=ansible or FakeAnsible())

    def test_a_gated_patch_is_check_run_on_a_clean_clone_with_the_host_fingerprinted_around_it(self):
        fake = FakeAnsible()
        result = self.check(self.patch('- name: b\n  ansible.builtin.debug: {msg: b}\n'), ansible=fake)
        self.assertEqual(result['status'], 'checked', result)
        self.assertIn('changed: [node-2]', result['output'])
        kinds = [argv[0] for argv, _ in fake.calls]
        self.assertEqual(kinds, ['ansible', 'ansible-playbook', 'ansible'])
        argv, cwd = fake.calls[1]
        self.assertTrue({'--check', '--diff'} <= set(argv))
        self.assertEqual(argv[argv.index('--limit') + 1], 'node-2')
        self.assertNotEqual(Path(cwd).resolve(), (self.lab / 'ansible').resolve())  # never the user's checkout
        self.assertFalse(Path(cwd).exists())  # clone removed afterwards
        self.assertNotIn('b', (self.lab / 'ansible' / 'roles' / 'x' / 'tasks' / 'main.yml').read_text().split('msg: a')[1])

    def test_a_refused_patch_never_reaches_ansible(self):
        fake = FakeAnsible()
        result = self.check(self.patch('- name: b\n  ansible.builtin.copy: {dest: /x, content: x}\n  check_mode: false\n'), ansible=fake)
        self.assertEqual(result['status'], 'refused')
        self.assertIn('check_mode', result['refusals'][0])
        self.assertEqual(fake.calls, [])

    def test_a_patch_that_does_not_apply_never_reaches_ansible(self):
        fake = FakeAnsible()
        bad = self.patch('- name: b\n  ansible.builtin.debug: {msg: b}\n').replace('msg: a', 'msg: zzz')
        result = self.check(bad, ansible=fake)
        self.assertEqual(result['status'], 'does-not-apply')
        self.assertEqual(fake.calls, [])

    def test_playbooks_outside_the_ansible_directory_or_missing_are_refused(self):
        for playbook in ('../x.yml', '/etc/passwd', 'missing.yml', 'inventory/hosts.ini'):
            with self.subTest(playbook=playbook):
                fake = FakeAnsible()
                result = self.check(self.patch('# c\n'), playbook=playbook, ansible=fake)
                self.assertEqual(result['status'], 'refused')
                self.assertEqual(fake.calls, [])

    def test_a_host_that_changed_during_the_check_run_is_a_guard_breach(self):
        result = self.check(self.patch('# c\n'), ansible=FakeAnsible(fingerprints=('state-1', 'state-2')))
        self.assertEqual(result['status'], 'guard-breach')
        self.assertIn('-state-1', result['fingerprint_diff'])
        self.assertIn('+state-2', result['fingerprint_diff'])

    def test_a_failed_fingerprint_stops_before_the_check_run(self):
        class Down(FakeAnsible):
            def __call__(self, argv, cwd, timeout):
                self.calls.append((argv, cwd))
                return 4, 'node-2 | UNREACHABLE!'
        fake = Down()
        result = self.check(self.patch('# c\n'), ansible=fake)
        self.assertEqual(result['status'], 'unreachable')
        self.assertEqual(len(fake.calls), 1)


if __name__ == '__main__':
    unittest.main()
