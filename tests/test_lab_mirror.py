import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRROR, SYNC = ROOT / 'ops' / 'lab' / 'mirror.sh', ROOT / 'ops' / 'lab' / 'sync.sh'


def sh(*args, cwd=None, check=True):
    result = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True,
                            env={'PATH': '/usr/bin:/bin:/usr/local/bin', 'HOME': str(cwd or '/tmp'),
                                 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                                 'GIT_COMMITTER_EMAIL': 't@t'})
    if check and result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result


@unittest.skipUnless(shutil.which('git'), 'needs git')
class MirrorTests(unittest.TestCase):
    """Guard ladder L2 (unit 09): the factory can only publish gflo/* branches."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.github = self.dir / 'github.git'  # stands in for the user's repository
        sh('git', 'init', '-q', '--bare', '-b', 'main', self.github)
        seed = self.dir / 'seed'
        sh('git', 'init', '-q', '-b', 'main', seed)
        (seed / 'a.txt').write_text('a\n')
        sh('git', 'add', '.', cwd=seed)
        sh('git', 'commit', '-qm', 'seed', cwd=seed)
        sh('git', 'push', '-q', self.github, 'main', cwd=seed)
        self.mirror = self.dir / 'mirror.git'
        sh(MIRROR, self.mirror, self.github)
        self.work = self.dir / 'work'
        sh('git', 'clone', '-q', self.mirror, self.work)
        (self.work / 'a.txt').write_text('changed\n')
        sh('git', 'commit', '-qam', 'factory change', cwd=self.work)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def main_of(self, repo):
        return sh('git', '--git-dir', repo, 'rev-parse', 'main').stdout.strip()

    def test_the_mirror_takes_gflo_branches_and_refuses_main_tags_and_other_branches(self):
        self.assertEqual(sh('git', 'push', '-q', 'origin', 'HEAD:refs/heads/gflo/fix-1', cwd=self.work, check=False).returncode, 0)
        for ref in ('HEAD:refs/heads/main', 'HEAD:refs/heads/feature', 'HEAD:refs/tags/v1', 'HEAD:refs/heads/gflo'):
            with self.subTest(ref=ref):
                pushed = sh('git', 'push', 'origin', ref, cwd=self.work, check=False)
                self.assertNotEqual(pushed.returncode, 0)
                self.assertIn('only gflo/', pushed.stderr)

    def test_sync_publishes_only_gflo_branches_even_if_the_mirror_holds_another_main(self):
        before = self.main_of(self.github)
        sh('git', 'push', '-q', 'origin', 'HEAD:refs/heads/gflo/fix-1', cwd=self.work)
        head = sh('git', 'rev-parse', 'HEAD', cwd=self.work).stdout.strip()
        sh('git', '--git-dir', self.mirror, 'update-ref', 'refs/heads/main', head)  # bypass the hook, as an attacker on the host could
        sh(SYNC, self.mirror, self.github)
        self.assertEqual(self.main_of(self.github), before)
        self.assertEqual(sh('git', '--git-dir', self.github, 'rev-parse', 'gflo/fix-1').stdout.strip(), head)


    def test_sync_ignores_the_mirrors_remote_config_and_hooks(self):
        sh('git', 'push', '-q', 'origin', 'HEAD:refs/heads/gflo/fix-1', cwd=self.work)
        elsewhere = self.dir / 'elsewhere.git'
        sh('git', 'init', '-q', '--bare', elsewhere)
        sh('git', '--git-dir', self.mirror, 'remote', 'set-url', '--push', 'upstream', elsewhere)
        hook = self.mirror / 'hooks' / 'pre-push'
        marker = self.dir / 'hook-ran'
        hook.write_text(f'#!/bin/sh\ntouch {marker}\n')
        hook.chmod(0o755)
        sh(SYNC, self.mirror, self.github)
        self.assertFalse(marker.exists())
        self.assertEqual(sh('git', '--git-dir', elsewhere, 'for-each-ref').stdout, '')
        self.assertTrue(sh('git', '--git-dir', self.github, 'rev-parse', 'gflo/fix-1').stdout.strip())

    def test_branches_that_change_workflows_or_hooks_are_refused_and_others_still_published(self):
        sh('git', 'push', '-q', 'origin', 'HEAD:refs/heads/gflo/fix-1', cwd=self.work)
        for name, path in (('ci', '.github/workflows/x.yml'), ('hook', '.githooks/pre-commit')):
            sh('git', 'checkout', '-q', '-b', name, 'origin/main', cwd=self.work)
            (self.work / path).parent.mkdir(parents=True, exist_ok=True)
            (self.work / path).write_text('x\n')
            sh('git', 'add', '.', cwd=self.work)
            sh('git', 'commit', '-qm', name, cwd=self.work)
            sh('git', 'push', '-q', 'origin', f'HEAD:refs/heads/gflo/{name}', cwd=self.work)
        synced = sh(SYNC, self.mirror, self.github, check=False)
        self.assertEqual(synced.returncode, 1)
        self.assertIn('refused gflo/ci', synced.stderr)
        self.assertIn('refused gflo/hook', synced.stderr)
        refs = sh('git', '--git-dir', self.github, 'for-each-ref', '--format=%(refname)').stdout.split()
        self.assertEqual(sorted(refs), ['refs/heads/gflo/fix-1', 'refs/heads/main'])


if __name__ == '__main__':
    unittest.main()
