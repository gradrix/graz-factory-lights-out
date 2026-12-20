import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'ops/models/fetch_qwen4.sh'


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source, self.target = self.tmp / 'source', self.tmp / 'model'
        (self.source / 'sub').mkdir(parents=True)
        lines = []
        for name in ('config.json', 'sub/weights.bin'):
            data = name.encode() * 50
            (self.source / name).write_bytes(data)
            lines.append(f'{hashlib.sha256(data).hexdigest()}  {name}\n')
        (self.tmp / 'sums').write_text(''.join(lines))

    def run_fetch(self, *args):
        env = dict(os.environ, QWEN4_SUMS=str(self.tmp / 'sums'), QWEN4_URL=self.source.as_uri(), VLLM_MODEL_DIR=str(self.target))
        return subprocess.run(['bash', str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def test_fetches_then_skips_what_is_there(self):
        first = self.run_fetch()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual((self.target / 'sub/weights.bin').read_bytes(), (self.source / 'sub/weights.bin').read_bytes())
        self.assertNotIn('fetching', self.run_fetch().stdout)

    def test_wrong_content_is_refused(self):
        (self.source / 'config.json').write_text('changed upstream')
        result = self.run_fetch()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.target / 'config.json').exists())

    def test_check_finds_damage(self):
        self.run_fetch()
        (self.target / 'config.json').write_text('damaged')
        self.assertNotEqual(self.run_fetch('--check').returncode, 0)


if __name__ == '__main__':
    unittest.main()
