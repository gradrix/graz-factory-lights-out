"""External baselines (ops/benchmark/external.py): public tasks only, harness failures unscored, one identity per OUT."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))

import external  # noqa: E402


def bench(root, groups):
    (Path(root) / 'manifest.json').write_text(json.dumps({'small': groups}))
    return root


class PublicOnly(unittest.TestCase):
    def test_private_sources_are_refused_before_anything_is_read(self):
        with self.assertRaises(SystemExit) as raised:
            external.score('/nonexistent', Path('/nonexistent/out'), 'm', '/nonexistent', 'h', source='rc')
        self.assertIn('not a public source', str(raised.exception))

    def test_the_public_group_is_found_by_source(self):
        with tempfile.TemporaryDirectory() as root:
            bench(root, [{'tasks': 'small/tasks-rc', 'source': 'rc', 'commits': ['a']},
                         {'tasks': 'small/tasks-gflo', 'source': 'gflo', 'commits': ['b']}])
            self.assertEqual(external.group_of(root, 'gflo')['commits'], ['b'])


class HarnessFailures(unittest.TestCase):
    def run_dir(self, root, meta):
        run = Path(root) / 'patches' / 'c1' / 'r1'
        run.mkdir(parents=True)
        (run / 'meta.json').write_text(json.dumps(meta))
        return run

    def test_a_provider_or_harness_error_is_unscored_and_never_reaches_the_sandbox(self):
        with tempfile.TemporaryDirectory() as root:
            run = self.run_dir(root, {'status': 'error', 'exit_code': 1, 'error': 'quota'})
            row = external.score_one(root, {'tasks': 'none', 'mined': 'none'}, root, 'c1', run, 'n')
        self.assertFalse(row['scored'])
        self.assertEqual(row['error'], 'quota')

    def test_an_unknown_status_is_unscored_too(self):
        with tempfile.TemporaryDirectory() as root:
            run = self.run_dir(root, {'exit_code': 0})
            self.assertFalse(external.score_one(root, {'tasks': 'none', 'mined': 'none'}, root, 'c1', run, 'n')['scored'])


class Identity(unittest.TestCase):
    def test_another_harness_in_the_same_out_is_refused(self):
        with tempfile.TemporaryDirectory() as out:
            external.claim(Path(out), 'm', 'codex-1/medium', 5)
            external.claim(Path(out), 'm', 'codex-1/medium', 5)  # same: fine
            with self.assertRaises(SystemExit):
                external.claim(Path(out), 'm', 'codex-2/medium', 5)
