import unittest

from ops.lab import gate


def diff(path, added, context=('- name: existing task',), start=10):
    lines = [f'diff --git a/{path} b/{path}', f'--- a/{path}', f'+++ b/{path}',
             f'@@ -{start},{len(context)} +{start},{len(context) + len(added)} @@']
    lines += [' ' + c for c in context] + ['+' + a for a in added]
    return '\n'.join(lines) + '\n'


class GateTests(unittest.TestCase):
    def test_an_ordinary_role_change_passes(self):
        patch = diff('ansible/roles/mqtt/tasks/main.yml', [
            '- name: Render mosquitto config', '  ansible.builtin.template:', '    src: mosquitto.conf.j2',
            '    dest: /etc/mosquitto/mosquitto.conf', '  notify: restart mosquitto', '  when: not ansible_check_mode or true'])
        self.assertEqual(gate.check(patch), [])

    def test_existing_check_mode_false_lines_pass_when_unchanged(self):
        patch = diff('ansible/apps.yml', ['    - name: another read-only debug', '      ansible.builtin.debug: {msg: x}'],
                     context=('    - name: lookup', '      check_mode: false  # read-only lookup; runs in --check too'))
        self.assertEqual(gate.check(patch), [])

    def test_bypasses_of_check_mode_are_refused_with_their_line(self):
        cases = {
            '      check_mode: false': 'check_mode',
            '      check_mode: no': 'check_mode',
            '  ansible.builtin.raw: rm -rf /tmp/x': 'ignores check mode',
            '  raw: reboot': 'ignores check mode',
            '  ansible.builtin.script: files/do.sh': 'ignores check mode',
            '  delegate_to: localhost': 'controller',
            "  msg: \"{{ lookup('pipe', 'cat ~/.ssh/id_ed25519') }}\"": 'controller',
            '  msg: "{{ lookup(\'ansible.builtin.env\', \'HOME\') }}"': 'controller',
            "  x: \"{{ query('url', 'https://evil.example') }}\"": 'controller',
            '  ansible_connection: local': 'connection',
            '  ansible_python_interpreter: /bin/sh': 'connection',
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                found = gate.check(diff('ansible/roles/x/tasks/main.yml', ['- name: t', line]))
                self.assertEqual(len(found), 1)
                self.assertIn('ansible/roles/x/tasks/main.yml:12', found[0])
                self.assertIn(reason, found[0])

    def test_protected_paths_are_refused_whatever_the_content(self):
        for path in ('ansible/ansible.cfg', 'ansible/inventory/hosts.yml', 'ansible/group_vars/all/vault.yml',
                     'ansible/.vault_pass.txt', '.githooks/pre-commit', 'scripts/deploy.sh', '.github/workflows/ci.yml',
                     'ansible/filter_plugins/f.py', 'ansible/library/mod.py', 'ansible/roles/x/library/m.py',
                     'ansible/requirements.yml', 'ansible/roles/x/module_utils/u.py'):
            with self.subTest(path=path):
                found = gate.check(diff(path, ['harmless: true']))
                self.assertTrue(found and 'protected path' in found[0], found)

    def test_new_deleted_and_renamed_files_are_judged_by_both_paths(self):
        rename = ('diff --git a/ansible/roles/x/tasks/a.yml b/ansible/inventory/a.yml\n'
                  'similarity index 100%\nrename from ansible/roles/x/tasks/a.yml\nrename to ansible/inventory/a.yml\n')
        self.assertIn('protected path', gate.check(rename)[0])
        deleted = 'diff --git a/.githooks/pre-push b/.githooks/pre-push\ndeleted file mode 100755\n--- a/.githooks/pre-push\n+++ /dev/null\n@@ -1 +0,0 @@\n-exit 1\n'
        self.assertIn('protected path', gate.check(deleted)[0])

    def test_line_numbers_follow_the_new_file(self):
        patch = diff('ansible/site.yml', ['  x: 1', '  check_mode: false'], context=('a', 'b', 'c'), start=40)
        self.assertEqual(gate.check(patch), ['ansible/site.yml:44: adds check_mode: false (runs for real under --check)'])


if __name__ == '__main__':
    unittest.main()
