"""ops/image/launch.py: the container starts only with a private, complete Immich settings file and the model files in place."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'image'))

import launch  # noqa: E402


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        patch = mock.patch.object(launch, 'STATE', self.state)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)
        self.path = self.state / 'immich.env'

    def write(self, text, mode=0o600):
        self.path.write_text(text)
        self.path.chmod(mode)

    def refused(self, fragment):
        with self.assertRaises(SystemExit) as caught:
            launch.settings()
        self.assertIn(fragment, str(caught.exception))

    def test_a_complete_private_file_is_accepted(self):
        self.write('IMMICH_URL=https://immich.example\nIMMICH_API_KEY=k\nIMMICH_ALBUM=Generated\n')
        self.assertEqual(launch.settings(), self.path)

    def test_missing_file_group_readable_file_and_symlink_are_refused(self):
        self.refused('is missing')
        self.write('IMMICH_URL=u\nIMMICH_API_KEY=k\n', 0o640)
        self.refused('chmod 600')
        self.path.unlink()
        real = self.state / 'real'
        real.write_text('IMMICH_URL=u\nIMMICH_API_KEY=k\n')
        real.chmod(0o600)
        self.path.symlink_to(real)
        self.refused('is missing')

    def test_missing_key_or_unexpected_setting_is_refused(self):
        self.write('IMMICH_URL=u\n')
        self.refused('IMMICH_API_KEY')
        self.write('IMMICH_URL=u\nIMMICH_API_KEY=k\nAWS_SECRET=x\n')
        self.refused('nothing else')

    def test_snapshot_directory_names_the_commit_when_there_is_no_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(launch, 'ROOT', Path(tmp) / 'abc1234'):
                self.assertEqual(launch.sha(), 'abc1234')


if __name__ == '__main__':
    unittest.main()
