"""Runs tests/test_hosted_auth.sh (the staged Codex login: no refresh token or secrets leave acer) in the suite."""
import shutil
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / 'test_hosted_auth.sh'


@unittest.skipUnless(all(shutil.which(t) for t in ('bash', 'jq', 'dash', 'base64')), 'bash, jq, dash and base64 needed')
class HostedAuthScript(unittest.TestCase):
    def test_the_offline_fixture_passes(self):
        done = subprocess.run(['bash', str(SCRIPT)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])
        self.assertIn('hosted auth offline fixture: PASS', done.stdout + done.stderr)


if __name__ == '__main__':
    unittest.main()
