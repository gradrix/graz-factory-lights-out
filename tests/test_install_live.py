"""The controller runs from a deploy checkout of pushed commits (ops/controller/install_live.sh, unit 30)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops' / 'controller' / 'install_live.sh'


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class InstallLive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        work = self.root / 'work'
        work.mkdir()
        git('init', '-q', '-b', 'main', cwd=work)
        (work / 'a').write_text('1\n')
        git('-c', 'user.email=t@t', '-c', 'user.name=t', 'add', '.', cwd=work)
        git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qm', 'one', cwd=work)
        self.remote = self.root / 'remote.git'
        git('clone', '-q', '--bare', str(work), str(self.remote))
        self.work = work
        bin_ = self.root / 'bin'
        bin_.mkdir()
        (bin_ / 'systemctl').write_text(f'#!/bin/sh\necho "$*" >> {self.root}/systemctl.log\n')
        (bin_ / 'systemctl').chmod(0o755)
        self.env = dict(os.environ, PATH=f'{bin_}:{os.environ["PATH"]}', GFLO_LIVE=str(self.root / 'live'),
                        GFLO_LIVE_REMOTE=str(self.remote), SYSTEMD_USER_DIR=str(self.root / 'units'))

    def install(self):
        return subprocess.run(['bash', str(SCRIPT)], env=self.env, capture_output=True, text=True, timeout=60)

    def test_clones_installs_units_that_run_the_checkout_and_follows_pushes(self):
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        service = (self.root / 'units' / 'gflo-issues.service').read_text()
        self.assertIn('ExecStartPre=-/usr/bin/git -C %h/gflo-live pull --ff-only -q', service)
        self.assertIn('ExecStart=%h/gflo-live/ops/controller/issues.sh', service)
        self.assertIn('ExecStart=%h/gflo-live/ops/controller/pathguard.sh', (self.root / 'units' / 'gflo-pathguard.service').read_text())
        for unit in (ROOT / 'ops' / 'controller' / 'systemd').glob('gflo-[ip]*'):  # the steward writes notes in a working tree
            self.assertNotIn('repos/gflo', unit.read_text(), unit)  # nothing runs from a working tree
        self.assertIn('enable -q --now gflo-issues.timer gflo-pathguard.timer', (self.root / 'systemctl.log').read_text())
        (self.work / 'a').write_text('2\n')
        git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qam', 'two', cwd=self.work)
        git('push', '-q', str(self.remote), 'main', cwd=self.work)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual((self.root / 'live' / 'a').read_text(), '2\n')

    def test_a_checkout_with_local_changes_is_refused(self):
        self.assertEqual(self.install().returncode, 0)
        (self.root / 'live' / 'a').write_text('edited by hand\n')
        done = self.install()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('local changes', done.stderr)


if __name__ == '__main__':
    unittest.main()
