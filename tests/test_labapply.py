"""Applying a factory change to home-lab on its own (ops/controller/labapply.sh, product decision 007): only changes
with a known effect, a dry run first, health compared before and after, revert on harm, a circuit breaker."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'ops' / 'controller' / 'labapply.sh'
# curl: Prometheus answers from $FAKE/down (one "job instance" per line, the targets down now); core names from
# $FAKE/codes ("substring code" lines, default 200)
CURL = r'''#!/bin/sh
for a; do case "$a" in http*) url=$a ;; esac; done
case "$url" in
  */api/v1/query) [ -f "$FAKE/prom-dead" ] && exit 22
    printf '{"data":{"result":['; sep=''
    while read -r job inst; do [ -n "$job" ] && printf '%s{"metric":{"job":"%s","instance":"%s"}}' "$sep" "$job" "$inst" && sep=','; done < "$FAKE/down" 2>/dev/null
    printf ']}}'; exit 0 ;;
esac
code=200
while read -r k c; do case "$url" in *"$k"*) code=$c; break ;; esac; done < "$FAKE/codes" 2>/dev/null
printf %s "$code"
'''
# ansible-playbook: logs "BOOK MODE"; $FAKE/fail-check fails dry runs; $FAKE/harm (a "job instance" line) is added to
# the down targets by a real apply of a book that is not reverted yet (the playbook file still has its change)
ANSIBLE = r'''#!/bin/sh
book=$1; shift
mode=apply; case "$*" in *--check*) mode=check ;; esac
echo "$book $mode" >> "$FAKE/ansible.log"
[ "$mode" = check ] && [ -f "$FAKE/fail-check" ] && exit 2
if [ "$mode" = apply ] && [ -f "$FAKE/harm" ]; then
  if grep -q harmful "$book" 2>/dev/null || grep -rq harmful roles 2>/dev/null; then cat "$FAKE/harm" >> "$FAKE/down"
  else grep -vxF "$(cat "$FAKE/harm")" "$FAKE/down" > "$FAKE/down.new" 2>/dev/null; mv "$FAKE/down.new" "$FAKE/down"; fi
fi
exit 0
'''


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@l', GIT_COMMITTER_NAME='T',
                                   GIT_COMMITTER_EMAIL='t@l')).stdout.strip()


@unittest.skipUnless(shutil.which('bash') and shutil.which('flock') and shutil.which('jq') and shutil.which('git'), 'bash, flock, jq, git')
class LabApply(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.fake)
        bin_ = self.fake / 'bin'
        bin_.mkdir()
        for name, text in (('curl', CURL), ('fake-ansible', ANSIBLE)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.work = self.fake / 'work'
        files = {'ansible/leds.yml': '- hosts: leds\n  roles:\n    - role: leds_service\n',
                 'ansible/site.yml': '- hosts: all\n  roles:\n    - role: common\n    - role: leds_service\n',
                 'ansible/roles/leds_service/tasks/main.yml': '- debug: msg=ok\n',
                 'ansible/roles/common/tasks/main.yml': '- debug: msg=ok\n',
                 'ansible/group_vars/all/vars.yml': 'a: 1\n', 'README.md': 'lab\n'}
        for name, text in files.items():
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text)
        git('init', '-q', '-b', 'main', str(self.work))
        git('add', '.', cwd=self.work)
        git('commit', '-qm', 'seed', cwd=self.work)
        self.remote = self.fake / 'remote.git'
        git('clone', '-q', '--bare', str(self.work), str(self.remote))
        git('remote', 'add', 'origin', str(self.remote), cwd=self.work)
        (self.fake / 'down').write_text('rig monster-gaming-pc\n')  # already down before: not harm
        self.env = dict(os.environ, PATH=f'{bin_}:{os.environ["PATH"]}', FAKE=str(self.fake), XDG_RUNTIME_DIR=str(self.fake),
                        GFLO_HOMELAB_CLONE=str(self.fake / 'clone'), GFLO_HOMELAB_REMOTE=str(self.remote),
                        GFLO_VAULT_PASS='/dev/null', GFLO_ANSIBLE='fake-ansible', GFLO_LABAPPLY_SETTLE_S='0',
                        GFLO_LABAPPLY_STATE=str(self.fake / 'state'), GFLO_PROMETHEUS='https://prom.example',
                        GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@l', GIT_COMMITTER_NAME='T', GIT_COMMITTER_EMAIL='t@l')

    def change(self, files, branch='factory'):
        """A factory branch on the remote, then its merge into main as Forgejo makes it; returns (head, merge)."""
        git('checkout', '-q', '-B', branch, 'main', cwd=self.work)
        for name, text in files.items():
            (self.work / name).write_text(text)
        git('commit', '-qam', 'change', cwd=self.work)
        head = git('rev-parse', 'HEAD', cwd=self.work)
        git('push', '-q', 'origin', branch, cwd=self.work)
        git('checkout', '-q', 'main', cwd=self.work)
        git('merge', '-q', '--no-ff', '-m', 'merge', branch, cwd=self.work)
        merge = git('rev-parse', 'HEAD', cwd=self.work)
        return head, merge

    def publish(self):
        git('push', '-q', 'origin', 'main', cwd=self.work)

    def lab(self, *args):
        return subprocess.run(['bash', str(LAB), *args], env=self.env, capture_output=True, text=True, timeout=120)

    def calls(self):
        path = self.fake / 'ansible.log'
        return path.read_text().splitlines() if path.exists() else []

    def test_a_role_change_is_dry_run_then_applied_and_healthy(self):
        head, merge = self.change({'ansible/roles/leds_service/tasks/main.yml': '- debug: msg=new\n'})
        done = self.lab('check', head)
        self.assertEqual((done.returncode, done.stdout.split()), (0, ['leds.yml']), done.stderr)
        self.assertEqual(self.calls(), ['leds.yml check'])
        self.publish()
        done = self.lab('apply', merge)
        self.assertEqual((done.returncode, done.stdout.split()), (0, ['leds.yml']), done.stderr)
        self.assertEqual(self.calls()[-1], 'leds.yml apply')
        self.assertFalse((self.fake / 'state' / 'labapply-paused').exists())

    def test_harm_is_reverted_applied_again_and_pauses_further_applies(self):
        (self.fake / 'harm').write_text('node leds\n')
        head, merge = self.change({'ansible/roles/leds_service/tasks/main.yml': '- debug: msg=harmful\n'})
        self.publish()
        done = self.lab('apply', merge)
        self.assertEqual(done.returncode, 2, done.stderr)  # harm, reverted, healthy again
        self.assertEqual(self.calls(), ['leds.yml apply', 'leds.yml apply'])
        self.assertEqual(git('show', 'main:ansible/roles/leds_service/tasks/main.yml', cwd=self.remote), '- debug: msg=ok')
        self.assertIn('node leds', (self.fake / 'state' / 'labapply-paused').read_text())
        head2, merge2 = self.change({'ansible/leds.yml': '- hosts: leds\n'}, branch='next')
        self.assertEqual(self.lab('check', head2).returncode, 1)  # paused: nothing more, not even a dry run
        self.assertEqual(len(self.calls()), 2)

    def test_a_caller_holding_the_lab_lock_is_not_blocked_by_it(self):
        """A caller that holds gflo-route.lock on fd 8 (Hermes infrarelease, from its pause check through the merge)
        runs labapply under that same lock instead of waiting for itself forever."""
        head, _ = self.change({'ansible/leds.yml': '- hosts: leds\n'})
        held = ('exec 8>"$XDG_RUNTIME_DIR/gflo-route.lock"; flock -n 8 || exit 9; '
                f'bash "{LAB}" check {head}; exit $?')  # a child (no exec): the caller keeps its fd and lock
        done = subprocess.run(['bash', '-c', held], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.split()), (0, ['leds.yml']), done.stderr)

    def test_another_holder_of_the_lab_lock_still_blocks(self):
        head, _ = self.change({'ansible/leds.yml': '- hosts: leds\n'})
        holder = subprocess.Popen(['flock', str(self.fake / 'gflo-route.lock'), 'sleep', '30'])
        self.addCleanup(holder.kill)
        import time; time.sleep(0.5)
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run(['bash', str(LAB), 'check', head], env=self.env, capture_output=True, text=True, timeout=5)

    def test_targets_already_down_are_not_harm(self):
        head, merge = self.change({'ansible/leds.yml': '- hosts: leds\n  roles: [leds_service]\n'})
        self.publish()
        self.assertEqual(self.lab('apply', merge).returncode, 0)

    def test_changes_without_a_known_effect_are_refused_before_anything_runs(self):
        for files in ({'ansible/group_vars/all/vars.yml': 'a: 2\n'}, {'ansible/site.yml': '- hosts: all\n'},
                      {'ansible/roles/common/tasks/main.yml': '- debug: msg=x\n'}):  # common: only site.yml uses it
            with self.subTest(files):
                head, _ = self.change(files, branch='b' + str(abs(hash(str(files))))[:6])
                git('reset', '-q', '--hard', 'HEAD~1', cwd=self.work)
                done = self.lab('check', head)
                self.assertEqual(done.returncode, 1)
                self.assertTrue(done.stdout.startswith('refuse:'), done.stdout)
        self.assertEqual(self.calls(), [])

    def test_a_failed_dry_run_or_an_unreadable_prometheus_changes_nothing(self):
        (self.fake / 'fail-check').touch()
        head, merge = self.change({'ansible/leds.yml': '- hosts: leds\n'})
        self.assertEqual(self.lab('check', head).returncode, 1)
        (self.fake / 'fail-check').unlink()
        (self.fake / 'prom-dead').touch()
        self.publish()
        self.assertEqual(self.lab('apply', merge).returncode, 1)
        self.assertEqual(self.calls(), ['leds.yml check'])

    def test_markdown_only_needs_no_apply(self):
        head, merge = self.change({'README.md': 'more\n'})
        self.assertEqual((self.lab('check', head).returncode, self.calls()), (0, []))


if __name__ == '__main__':
    unittest.main()
