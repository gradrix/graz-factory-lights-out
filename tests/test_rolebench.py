import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops.benchmark import rolebench

MANIFEST = {'small': [{'tasks': 'small/tasks-rc', 'mined': 'small/mined-rc', 'commits': ['a1', 'a2', 'a3'], 'source': 'x'},
                      {'tasks': 'small/tasks-g', 'mined': 'small/mined-g', 'commits': ['b1'], 'source': 'y'}]}
REGISTRY = {'image': 'sha256:' + 'a' * 64, 'models': {
    'm1': {'files': ['m1.gguf'], 'sizes': [1], 'sha256': ['0' * 64], 'args': {}, 'reasoning': 'high'},
    'm2': {'files': ['m2.gguf'], 'sizes': [1], 'sha256': ['1' * 64], 'args': {}}}}
BASE = {'endpoint': 'http://127.0.0.1:18000', 'model': 'x', 'api_key_file': '/k', 'image': 'sha256:img', 'reasoning': 'medium'}


class CellConfigTests(unittest.TestCase):
    def test_cell_config_names_the_model_and_its_reasoning_for_worker_and_reviewer(self):
        config = rolebench.cell_config(BASE, REGISTRY, 'm1', 'coder', 'none')
        self.assertEqual(config['model'], 'm1')
        self.assertEqual((config['reasoning'], config['review_reasoning']), ('high', 'high'))
        self.assertNotIn('skill_file', config)
        self.assertEqual(config['endpoint'], BASE['endpoint'])

    def test_a_model_without_recorded_reasoning_keeps_the_base_level(self):
        config = rolebench.cell_config(BASE, REGISTRY, 'm2', 'coder', 'none')
        self.assertEqual((config['reasoning'], config['review_reasoning']), ('medium', 'medium'))

    def test_a_skill_arm_points_at_the_pinned_skill_for_the_role(self):
        config = rolebench.cell_config(BASE, REGISTRY, 'm1', 'coder', 'sflo')
        self.assertEqual(Path(config['skill_file']), rolebench.SKILLS / 'sflo/s-dev')
        self.assertTrue((Path(config['skill_file']) / 'SKILL.md').is_file())

    def test_unknown_model_or_arm_is_refused(self):
        with self.assertRaises(SystemExit):
            rolebench.cell_config(BASE, REGISTRY, 'nope', 'coder', 'none')
        with self.assertRaises(SystemExit):
            rolebench.cell_config(BASE, REGISTRY, 'm1', 'coder', 'nope')


class ItemsTests(unittest.TestCase):
    def test_all_items_are_every_small_commit_grouped_by_source(self):
        self.assertEqual(rolebench.coder_groups(MANIFEST, 'all', {}),
                         [(MANIFEST['small'][0], ['a1', 'a2', 'a3']), (MANIFEST['small'][1], ['b1'])])

    def test_screen_items_keep_manifest_order_and_drop_empty_groups(self):
        subsets = {'screen': {'coder': ['a3', 'a1']}}
        self.assertEqual(rolebench.coder_groups(MANIFEST, 'screen', subsets), [(MANIFEST['small'][0], ['a1', 'a3'])])

    def test_committed_screen_subset_is_eight_seed_commits(self):
        seed = json.loads((rolebench.HERE / 'seed/manifest.json').read_text())
        groups = rolebench.coder_groups(seed, 'screen', json.loads(rolebench.SUBSETS.read_text()))
        self.assertEqual(sum(len(commits) for _, commits in groups), 8)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def test_out_is_bound_to_code_and_each_model_entry(self):
        with patch.object(rolebench, 'code_revision', return_value='c1'):
            rolebench.claim(self.out, REGISTRY, ["m1"], BASE)
            rolebench.claim(self.out, REGISTRY, ["m1", "m2"], BASE)  # adding a model is fine
            changed = json.loads(json.dumps(REGISTRY))
            changed['models']['m1']['args'] = {'c': 4096}
            with self.assertRaises(SystemExit):
                rolebench.claim(self.out, changed, ["m1"], BASE)
        with patch.object(rolebench, 'code_revision', return_value='c2'), self.assertRaises(SystemExit):
            rolebench.claim(self.out, REGISTRY, ["m2"], BASE)


class BindingTests(unittest.TestCase):
    def test_an_unknown_code_revision_is_refused(self):
        with tempfile.TemporaryDirectory() as out, patch.object(rolebench, "code_revision", return_value="unknown"), \
                self.assertRaises(SystemExit):
            rolebench.claim(Path(out), REGISTRY, ["m1"], BASE)

    def test_out_is_bound_to_the_base_config(self):
        with tempfile.TemporaryDirectory() as out, patch.object(rolebench, "code_revision", return_value="c1"):
            rolebench.claim(Path(out), REGISTRY, ["m1"], BASE)
            with self.assertRaises(SystemExit):
                rolebench.claim(Path(out), REGISTRY, ["m1"], dict(BASE, skill_adapter=False))

    def test_a_model_that_passes_preflight_on_a_rerun_loses_its_old_failure_record(self):
        with tempfile.TemporaryDirectory() as out, \
                patch.object(rolebench, "code_revision", return_value="c1"), \
                patch.object(rolebench, "drive", side_effect=lambda *a: None):
            with patch.object(rolebench, "preflight", side_effect=RuntimeError("down")):
                rolebench.run_coder(Path("/bench"), Path(out), BASE, REGISTRY, MANIFEST, ["m1"], ["none"], "all", {})
            self.assertTrue((Path(out) / "coder/m1/preflight.json").exists())
            with patch.object(rolebench, "preflight", side_effect=lambda config: None):
                rolebench.run_coder(Path("/bench"), Path(out), BASE, REGISTRY, MANIFEST, ["m1"], ["none"], "all", {})
            self.assertFalse((Path(out) / "coder/m1/preflight.json").exists())


class RunTests(unittest.TestCase):
    def test_cells_run_grouped_by_model_with_one_preflight_each(self):
        calls, preflights = [], []
        with tempfile.TemporaryDirectory() as out, \
                patch.object(rolebench, 'code_revision', return_value='c1'), \
                patch.object(rolebench, 'preflight', side_effect=lambda config: preflights.append(config['model'])), \
                patch.object(rolebench, 'drive', side_effect=lambda bench, group, cell, config, commits: calls.append(
                    (json.loads(Path(config).read_text())['model'], cell.name, tuple(commits)))):
            rolebench.run_coder(Path('/bench'), Path(out), BASE, REGISTRY, MANIFEST, ['m1', 'm2'], ['none', 'sflo'], 'all', {})
        self.assertEqual(preflights, ['m1', 'm2'])
        self.assertEqual([c[0] for c in calls], ['m1'] * 4 + ['m2'] * 4)
        self.assertEqual(calls[:4], [('m1', 'none', ('a1', 'a2', 'a3')), ('m1', 'none', ('b1',)),
                                     ('m1', 'sflo', ('a1', 'a2', 'a3')), ('m1', 'sflo', ('b1',))])

    def test_a_model_failing_preflight_is_skipped_and_recorded(self):
        calls = []
        def fail(config):
            if config['model'] == 'm1':
                raise RuntimeError('HTTP 400: reasoning_effort "high" is not supported')
        with tempfile.TemporaryDirectory() as out, \
                patch.object(rolebench, 'code_revision', return_value='c1'), \
                patch.object(rolebench, 'preflight', side_effect=fail), \
                patch.object(rolebench, 'drive', side_effect=lambda *a: calls.append(a)):
            rolebench.run_coder(Path('/bench'), Path(out), BASE, REGISTRY, MANIFEST, ['m1', 'm2'], ['none'], 'all', {})
            skipped = json.loads((Path(out) / 'coder/m1/preflight.json').read_text())
        self.assertIn('not supported', skipped['error'])
        self.assertEqual(len(calls), 2)  # m2 only, two groups


class ReportTests(unittest.TestCase):
    def test_report_counts_hidden_passes_per_cell_without_task_content(self):
        with tempfile.TemporaryDirectory() as out:
            cell = Path(out) / 'coder/m1/none'
            cell.mkdir(parents=True)
            rows = [{'commit': 'a1', 'arm': 'single', 'scored': True, 'hidden_pass': True, 'delivered': True, 'false_accept': False, 'elapsed_s': 100},
                    {'commit': 'a2', 'arm': 'single', 'scored': True, 'hidden_pass': False, 'delivered': False, 'false_accept': True, 'elapsed_s': 300},
                    {'commit': 'a3', 'arm': 'single', 'scored': False, 'exit_code': 'timeout', 'elapsed_s': 1800},
                    {'commit': 'a2', 'arm': 'single', 'scored': True, 'hidden_pass': True, 'delivered': True, 'false_accept': False, 'elapsed_s': 200}]
            (cell / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            summary = rolebench.summarize(Path(out))
        self.assertEqual(summary['coder']['m1']['none'],
                         {'items': 3, 'hidden_pass': 2, 'delivered': 2, 'false_accepts': 0, 'unscored': 1, 'median_s': 200})
        self.assertNotIn('a1', json.dumps(summary))


if __name__ == '__main__':
    unittest.main()
