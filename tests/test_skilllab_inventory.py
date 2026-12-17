import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.skilllab.inventory import inventory


class InventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.root = self.repo / 'skills'
        for name in ('entry', 'helper'):
            (self.root / name).mkdir(parents=True)
            (self.root / name / 'SKILL.md').write_text(name)
        self.ref = self.root / 'helper' / 'guide'
        self.ref.write_text('original')
        self.git('init', '-q')
        self.pin()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', self.repo, *args], text=True).strip()

    def pin(self):
        self.git('add', 'skills')
        self.git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'pin')
        self.sha = self.git('rev-parse', 'HEAD')

    def check(self):
        return inventory(self.repo, self.sha, self.root)

    def test_exact_snapshot(self):
        before = self.check()
        self.assertEqual(before['skills'], ['entry', 'helper'])
        self.assertEqual(before['revision'], self.sha)
        self.ref.write_text('changed')
        with self.assertRaises(ValueError):
            self.check()
        self.pin()
        self.assertNotEqual(before['fingerprint'], self.check()['fingerprint'])
        self.ref.unlink()
        with self.assertRaises(ValueError):
            self.check()

    def test_extra_or_linked_content(self):
        extra = self.root / 'extra'
        extra.write_text('extra')
        with self.assertRaises(ValueError):
            self.check()
        extra.unlink()
        extra.symlink_to(self.ref)
        with self.assertRaises(ValueError):
            self.check()
        self.pin()
        with self.assertRaises(ValueError):
            self.check()

    def test_missing_manifest_even_at_source(self):
        (self.root / 'helper' / 'SKILL.md').unlink()
        self.pin()
        with self.assertRaises(ValueError):
            self.check()
