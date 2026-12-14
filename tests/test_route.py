"""Routing a factory-built service through Caddy on node-1 (ops/controller/route.sh, product decision 007): one line in
home-lab, applied, checked, reverted when the lab stops answering. Fake remote (bare git), fake ansible and curl."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUTE = ROOT / 'ops' / 'controller' / 'route.sh'
SEED = 'factory_services:\n  []\n'
SMOKE = '{"path":"/operation","status":200,"contains":"demo"}'
# curl: the HTTP code for a URL comes from $FAKE/codes ("URL-substring code" lines, first match; default 200)
CURL = '''#!/bin/sh
all="$*"
for a; do case "$a" in http*) url=$a ;; esac; done
echo "$url" >> "$FAKE/curl.log"
code=200
while read -r k c; do case "$url" in *"$k"*) code=$c; break ;; esac; done < "$FAKE/codes" 2>/dev/null
# the page body ($FAKE/body, else "demo") goes to -o FILE; like curl, a body over --max-filesize fails (exit 63)
out= max=
while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift ;; --max-filesize) max=$2; shift ;; esac; shift; done
if [ -n "$out" ]; then
  if [ -f "$FAKE/body" ]; then cp "$FAKE/body" "$out"; else printf demo > "$out"; fi
  [ -z "$max" ] || [ "$(wc -c < "$out")" -le "$max" ] || exit 63
fi
[ "$code" = timeout ] && exit 28  # like curl -m: no complete answer in time
case "$all" in *time_total*) printf '%s 0.25' "$code" ;; *) printf %s "$code" ;; esac
'''
ANSIBLE = '''#!/bin/sh
echo "$* | $(grep -c 'name:' group_vars/all/factory_services.yml)" >> "$FAKE/ansible.log"
[ -f "$FAKE/codes.after-apply" ] && cp "$FAKE/codes.after-apply" "$FAKE/codes" && rm "$FAKE/codes.after-apply"
exit 0
'''


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which('bash') and shutil.which('flock') and shutil.which('git') and shutil.which('jq'), 'bash, flock, git and jq needed')
class Route(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.fake)
        bin_ = self.fake / 'bin'
        bin_.mkdir()
        for name, text in (('curl', CURL), ('fake-ansible', ANSIBLE)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        seed = self.fake / 'seed'
        (seed / 'ansible' / 'group_vars' / 'all').mkdir(parents=True)
        (seed / 'ansible' / 'group_vars' / 'all' / 'factory_services.yml').write_text(SEED)
        git('init', '-q', '-b', 'main', str(seed))
        git('add', '.', cwd=seed)
        git('-c', 'user.name=T', '-c', 'user.email=t@l', 'commit', '-qm', 'seed', cwd=seed)
        self.remote = self.fake / 'remote.git'
        git('clone', '-q', '--bare', str(seed), str(self.remote))
        self.env = dict(os.environ, PATH=f'{bin_}:{os.environ["PATH"]}', FAKE=str(self.fake), XDG_RUNTIME_DIR=str(self.fake),
                        GFLO_HOMELAB_CLONE=str(self.fake / 'clone'), GFLO_HOMELAB_REMOTE=str(self.remote),
                        GFLO_VAULT_PASS='/dev/null', GFLO_ROUTE_WAIT_S='0', GFLO_ANSIBLE='fake-ansible',
                        GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@l', GIT_COMMITTER_NAME='T', GIT_COMMITTER_EMAIL='t@l')

    def route(self, *args):
        return subprocess.run(['bash', str(ROUTE), 'add', *args, SMOKE], env=self.env, capture_output=True, text=True, timeout=120)

    def listed(self):
        return git('show', 'main:ansible/group_vars/all/factory_services.yml', cwd=self.remote)

    def log(self, name):
        path = self.fake / name
        return path.read_text().splitlines() if path.exists() else []

    def test_a_service_is_routed_once_and_applied_to_node_1(self):
        done = self.route('control-plane', '18100', '/health')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.listed(), 'factory_services:\n  - { name: control-plane, host: monster-gaming-pc, '
                                        'upstream: "100.64.0.5:18100", probe: /health }')
        self.assertEqual(self.log('ansible.log'), ['site.yml --tags headscale --limit node-1 --vault-password-file /dev/null | 1'])
        self.assertIn('https://control-plane.ts.vpn.lmgx.site/health', self.log('curl.log'))
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 0)  # again: nothing to do
        self.assertEqual(len(self.log('ansible.log')), 1)
        self.assertEqual(self.route('recipes', '18101', '/').returncode, 0)
        self.assertEqual(self.listed().count('name:'), 2)

    def test_a_route_that_breaks_the_lab_is_reverted_and_applied_again(self):
        (self.fake / 'codes.after-apply').write_text('git.ts.vpn 502\n')  # the apply took Forgejo down
        done = self.route('control-plane', '18100', '/health')
        self.assertEqual(done.returncode, 2, done.stderr)  # and it stays down in this fake: page the owner
        self.assertEqual(self.listed(), SEED.strip())  # the line is gone again on main
        self.assertEqual(len(self.log('ansible.log')), 2)
        self.assertEqual(self.log('ansible.log')[1].split(' | ')[1], '0')  # re-applied without it

    def test_a_route_that_never_answers_is_reverted_and_the_lab_is_fine(self):
        (self.fake / 'codes').write_text('control-plane 502\n')
        done = self.route('control-plane', '18100', '/health')
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(self.listed(), SEED.strip())

    def test_a_healthy_route_with_a_broken_user_operation_is_not_accepted(self):
        (self.fake / 'codes').write_text('/operation 500\n')
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 1)
        self.assertEqual(self.listed(), SEED.strip())
        self.assertIn('https://control-plane.ts.vpn.lmgx.site/operation', self.log('curl.log'))
        (self.fake / 'codes').write_text('')
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 0)
        (self.fake / 'codes').write_text('/operation 500\n')
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 1)  # existing-route fast path

    def test_a_refused_user_operation_says_why(self):
        # 2026-12-14: control-plane's /services took over 15 s; the log said only "failed", so the next attempt could not know
        (self.fake / 'codes').write_text('/operation timeout\n')
        done = self.route('control-plane', '18100', '/health')
        self.assertEqual(done.returncode, 1)
        self.assertIn('operation check: /operation gave no complete answer within 15 s', done.stderr)
        (self.fake / 'codes').write_text('/operation 500\n')
        self.assertIn('operation check: /operation answered 500, expected 200', self.route('control-plane', '18100', '/health').stderr)
        (self.fake / 'codes').write_text('')
        done = self.route('control-plane', '18100', '/health')
        self.assertIn('operation check: /operation answered 200 in 0.25 s', done.stderr)

    def test_a_large_page_is_read_whole_for_the_user_operation(self):
        # 2026-12-13: control-plane's /services (123 KB) failed a 64 KiB read cap: a healthy release counted as failed
        (self.fake / 'body').write_text('x' * 120_000 + ' demo ' + 'y' * 3_000)
        done = self.route('control-plane', '18101', '/health')
        self.assertEqual(done.returncode, 0, done.stderr)
        (self.fake / 'body').write_text('x' * 123_000)  # the expected text missing: still refused
        done = subprocess.run(['bash', str(ROUTE), 'add', 'other', '18102', '/health', SMOKE], env=self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertNotEqual(done.returncode, 0)

    def test_nothing_changes_when_the_lab_is_already_down_or_the_input_is_bad(self):
        (self.fake / 'codes').write_text('grafana 503\n')
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 1)
        for args in (('git', '18100', '/'), ('Bad', '18100', '/'), ('ok', '80', '/'), ('ok', '18100', 'http://x'), ('ok', '1810a', '/')):
            with self.subTest(args):
                self.assertEqual(self.route(*args).returncode, 64)
        self.assertEqual((self.listed(), self.log('ansible.log')), (SEED.strip(), []))

    def test_a_listed_service_that_does_not_answer_is_applied_again_without_touching_other_commits(self):
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 0)
        other = self.fake / 'other'
        git('clone', '-q', str(self.remote), str(other))
        (other / 'README').write_text('owner change\n')
        git('add', '.', cwd=other)
        git('-c', 'user.name=T', '-c', 'user.email=t@l', 'commit', '-qm', 'owner change', cwd=other)
        git('push', '-q', 'origin', 'main', cwd=other)
        (self.fake / 'codes').write_text('control-plane 502\n')
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 1)
        self.assertEqual(git('log', '-1', '--format=%s', 'main', cwd=self.remote), 'owner change')  # nothing reverted

    def test_remove_takes_the_line_out_and_leaves_an_empty_list_valid(self):
        self.assertEqual(self.route('control-plane', '18100', '/health').returncode, 0)
        done = subprocess.run(['bash', str(ROUTE), 'remove', 'control-plane'], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.listed(), SEED.strip())
        self.assertEqual(self.log('ansible.log')[-1].split(' | ')[1], '0')
        again = subprocess.run(['bash', str(ROUTE), 'remove', 'control-plane'], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual((again.returncode, len(self.log('ansible.log'))), (0, 2))  # not listed: nothing applied


if __name__ == '__main__':
    unittest.main()
