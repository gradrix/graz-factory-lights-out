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
            external.score('/nonexistent', Path('/nonexistent/out'), 'm', '/nonexistent', 'h', source='someone-else')
        self.assertIn('not allowed for hosted models', str(raised.exception))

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


class PatchThatDoesNotApply(unittest.TestCase):
    def test_a_patch_the_base_does_not_take_is_unscored_not_a_zero(self):
        import subprocess
        with tempfile.TemporaryDirectory() as root:
            task = Path(root) / 'small/tasks/c1'
            (task / 'repo').mkdir(parents=True)
            (task / 'repo' / 'a.py').write_text('x = 1\n')
            run = Path(root) / 'patches/c1/r1'
            run.mkdir(parents=True)
            (run / 'meta.json').write_text(json.dumps({'status': 'done', 'exit_code': 0}))
            (run / 'patch.diff').write_text('--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-y = 1\n+y = 2\n')
            if subprocess.run(['git', '--version'], capture_output=True).returncode:
                self.skipTest('no git')
            row = external.score_one(root, {'tasks': 'small/tasks', 'mined': 'small/mined'}, root, 'c1', run, 'n')
        self.assertFalse(row['scored'])
        self.assertFalse(row['patch_applied'])


class ScoredRow(unittest.TestCase):
    def test_an_applied_patch_gets_the_checks_status_and_the_hidden_test_score(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as root:
            task = Path(root) / 'small/tasks/c1'
            (task / 'repo').mkdir(parents=True)
            (task / 'repo' / 'a.py').write_text('x = 1\n')
            run = Path(root) / 'patches/c1/r1'
            run.mkdir(parents=True)
            (run / 'meta.json').write_text(json.dumps({'status': 'done', 'exit_code': 0, 'input_tokens': 5}))
            (run / 'patch.diff').write_text('--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n')
            seen = {}

            def fake_score(mined, tasks, store, commit, tree, name, status, attempts):
                seen['tree'] = (Path(tree) / 'a.py').read_text()
                return {'commit': commit, 'run': name, 'factory_status': status, 'hidden_pass': True,
                        'delivered': status == 'accepted', 'false_accept': False}
            with mock.patch.object(external, 'accept', return_value=True), mock.patch.object(external, 'score_tree', fake_score):
                row = external.score_one(root, {'tasks': 'small/tasks', 'mined': 'small/mined'}, root, 'c1', run, 'ext-r1')
        self.assertEqual(seen['tree'], 'x = 2\n')
        self.assertTrue(row['scored'] and row['delivered'] and row['patch_applied'])
        self.assertEqual((row['run'], row['input_tokens']), ('ext-r1', 5))
