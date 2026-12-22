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

    def test_a_separate_reviewer_keeps_its_own_level_not_the_coders(self):
        mixed = dict(BASE, review_model='m2', review_reasoning='medium')
        config = rolebench.cell_config(mixed, REGISTRY, 'm1', 'coder', 'none')
        self.assertEqual((config['reasoning'], config['review_reasoning']), ('high', 'medium'))
        config = rolebench.cell_config(dict(BASE, review_model='m1'), REGISTRY, 'm2', 'coder', 'none')
        self.assertEqual((config['reasoning'], config['review_reasoning']), ('medium', 'high'))
        with self.assertRaises(SystemExit):
            rolebench.cell_config(dict(BASE, review_model='nope'), REGISTRY, 'm1', 'coder', 'none')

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
        self.assertEqual([c[0] for c in calls], ['m1'] * 8 + ['m2'] * 8)
        # one commit per drive, so the GPU lease can change hands between items (unit 28)
        self.assertEqual(calls[:5], [('m1', 'none', ('a1',)), ('m1', 'none', ('a2',)), ('m1', 'none', ('a3',)),
                                     ('m1', 'none', ('b1',)), ('m1', 'sflo', ('a1',))])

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
        self.assertEqual(len(calls), 4)  # m2 only, four commits in two groups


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


ITEMS = {'t1/ref': {'commit': 't1', 'label': 'correct', 'objective': 'o', 'patch': 'p', 'files': {'a.py': 'x = 1\ny = 2\n'}},
         't1/mut-1': {'commit': 't1', 'label': 'defective', 'objective': 'o', 'patch': 'p', 'files': {'a.py': 'x = 2\ny = 2\n'},
                      'mutation': {'path': 'a.py', 'line': 1, 'kind': 'constant'}},
         't2/mut-1': {'commit': 't2', 'label': 'defective', 'objective': 'o', 'patch': 'p', 'files': {'a.py': 'x = 2\ny = 2\n'},
                      'mutation': {'path': 'a.py', 'line': 1, 'kind': 'constant'}}}


def verdict(decision, line=1):
    findings = [] if decision != 'repair' else [{'severity': 'major', 'path': 'a.py', 'line': line, 'evidence': 'e', 'repair': 'r'}]
    return {'decision': decision, 'findings': findings, 'question': 'q' if decision == 'needs_input' else ''}


class QaTests(unittest.TestCase):
    def test_source_first_and_token_packing_keep_scope_and_order(self):
        item = dict(objective='A', patch='P', files={'z': '1', 'a': '2'}, private='secret')
        config = dict(BASE, qa_source_first=True, review_reasoning='high', qa_token_budget=10000)
        payload = rolebench.qa_payload(config, item)
        self.assertEqual(list(json.loads(payload)), ['files', 'objective', 'patch'])
        self.assertEqual(list(json.loads(payload)['files']), ['a', 'z'])
        self.assertNotIn('secret', payload)
        self.assertEqual(json.loads(payload), json.loads(rolebench.qa_payload(BASE, item)))
        with patch.object(rolebench.ModelWorker, '_request',
                          side_effect=[dict(count=n) for n in [500, 500, 30000, 50, 50]]):
            groups = list(rolebench.qa_groups(config, list(enumerate([item]*5)), 4))
        self.assertEqual([[k for k, item in g] for g in groups], [[0, 1], [2], [3, 4]])
        with patch.object(rolebench.ModelWorker, '_request', return_value=dict(count=True)), self.assertRaises(ValueError):
            list(rolebench.qa_groups(config, [(0, item)], 2))

    def test_batch_drains_before_checkpoint_and_preserves_input_order(self):
        from threading import Barrier
        barrier = Barrier(2, timeout=5)
        def run(client, config, key, item):
            client._before_model_call()
            if key < 2:
                barrier.wait()
            return dict(id=key, scored=key != 1)
        with patch.object(rolebench.gpu_turn, 'safe_point') as checkpoint, patch.object(rolebench, 'qa_row', run):
            rows = list(rolebench.qa_batches(BASE, [(i, {}) for i in range(3)], 2))
        self.assertEqual([(r['id'], r['scored'], r['qa_width']) for r in rows],
                         [(0, True, 2), (1, False, 2), (2, True, 2)])
        self.assertEqual(checkpoint.call_count, 2)
        checkpoint.assert_called_with(strict=True)
        with self.assertRaises(ValueError):
            list(rolebench.qa_batches(dict(BASE, review_model='codex:x'), [(0, {})], 2))

    def run_qa(self, out, answers, arms=('none',), models=('m1',)):
        seen = []
        def complete(client, system, payload, phase, timeout=120, schema=None):
            seen.append((client.config['model'], system, json.loads(payload)))
            assert schema['properties']['findings']['items']['properties']['path']['enum'] == ['a.py']
            answer = answers[json.loads(payload)['files']['a.py'] + json.loads(payload)['patch']]
            if isinstance(answer, Exception):
                raise answer
            return answer
        with patch.object(rolebench, 'code_revision', return_value='c1'), \
                patch.object(rolebench, 'preflight', side_effect=lambda config: None), \
                patch.object(rolebench, 'complete', side_effect=complete), \
                patch.object(rolebench.qa_items, 'load', return_value=sorted(ITEMS.items())):
            rolebench.run_qa(Path('/items'), Path(out), BASE, REGISTRY, list(models), list(arms))
        return seen

    def test_each_item_gets_one_review_request_with_objective_patch_and_files(self):
        answers = {'x = 1\ny = 2\np': verdict('pass'), 'x = 2\ny = 2\np': verdict('repair')}
        with tempfile.TemporaryDirectory() as out:
            seen = self.run_qa(out, answers, arms=('none', 'sflo'))
            rows = [json.loads(l) for l in (Path(out) / 'qa/m1/none/results.jsonl').read_text().splitlines()]
        self.assertEqual(len(seen), 6)
        self.assertEqual(set(seen[0][2]), {'objective', 'patch', 'files'})
        self.assertNotIn('ROLE SKILL', seen[0][1])
        self.assertIn('reviewed separately', seen[0][1])  # tests are hidden scorers, not part of the QA input
        self.assertIn('ROLE SKILL', seen[3][1])  # the sflo arm's QA skill is in the system prompt
        self.assertEqual({r['id']: r['decision'] for r in rows}, {'t1/mut-1': 'repair', 't1/ref': 'pass', 't2/mut-1': 'repair'})
        self.assertTrue(all(r['located'] for r in rows if r['label'] == 'defective'))

    def test_each_asked_item_is_preceded_by_a_checkpoint(self):
        answers = {'x = 1\ny = 2\np': verdict('pass'), 'x = 2\ny = 2\np': verdict('repair')}
        with tempfile.TemporaryDirectory() as out, patch.object(rolebench, 'checkpoint') as cp:
            seen = self.run_qa(out, answers, arms=('none', 'sflo'))
            self.assertEqual(cp.call_count, len(seen))
            self.run_qa(out, answers)  # all scored: nothing asked, no checkpoint
            self.assertEqual(cp.call_count, len(seen))

    def test_malformed_answers_and_errors_are_kept_apart_and_a_rerun_resumes(self):
        answers = {'x = 1\ny = 2\np': {'decision': 'maybe'}, 'x = 2\ny = 2\np': RuntimeError('HTTP 500')}
        with tempfile.TemporaryDirectory() as out:
            self.run_qa(out, answers)
            rows = {json.loads(l)['id']: json.loads(l) for l in (Path(out) / 'qa/m1/none/results.jsonl').read_text().splitlines()}
            self.assertTrue(rows['t1/ref']['malformed'])
            self.assertEqual(rows['t1/ref']['reason'], 'Invalid review schema')
            self.assertFalse(rows['t1/mut-1']['scored'])
            answers['x = 2\ny = 2\np'] = verdict('repair', line=9 if False else 2)
            seen = self.run_qa(out, answers)
            summary = rolebench.summarize(Path(out))['qa']['m1']['none']
        self.assertEqual(len(seen), 2)  # only the unscored items are asked again
        self.assertEqual(summary, {'correct': 1, 'accepted_correct': 0, 'defective': 2, 'caught': 2, 'located': 2,
                                   'needs_input': 0, 'malformed': 1, 'unscored': 0, 'balanced': 0.5, 'median_s': summary['median_s']})

    def test_items_are_bound_to_the_output_directory(self):
        with tempfile.TemporaryDirectory() as out:
            self.run_qa(out, {'x = 1\ny = 2\np': verdict('pass'), 'x = 2\ny = 2\np': verdict('repair')})
            changed = dict(ITEMS)
            changed.pop('t2/mut-1')
            with patch.object(rolebench, 'code_revision', return_value='c1'), \
                    patch.object(rolebench.qa_items, 'load', return_value=sorted(changed.items())), \
                    self.assertRaises(SystemExit):
                rolebench.run_qa(Path('/items'), Path(out), BASE, REGISTRY, ['m1'], ['none'])


class ResearcherTests(unittest.TestCase):
    ITEMS = [{'id': 'c1', 'kind': 'definition', 'question': 'q', 'answer': 'a.py:1', 'snapshot': 's'},
             {'id': 'w1', 'kind': 'pypi', 'key': 'httpx', 'question': 'q', 'snapshot': None}]

    def run_research(self, out, rows, arms=('none',)):
        seen = []

        def row(client, config, item, tools, skill):
            seen.append((config['model'], item['id'], 'ROLE SKILL' in skill))
            return dict(rows[item['id']], id=item['id'], kind=item['kind'])
        with patch.object(rolebench, 'code_revision', return_value='c1'), \
                patch.object(rolebench, 'preflight', side_effect=lambda config: None), \
                patch.object(rolebench.research, 'load', return_value=({'s': out}, self.ITEMS)), \
                patch.object(rolebench.research, 'research_row', side_effect=row):
            rolebench.run_research(Path('/items'), Path(out), BASE, REGISTRY, ['m1'], list(arms))
        return seen

    def test_each_item_once_per_arm_with_the_researcher_skill_and_a_rerun_resumes(self):
        with tempfile.TemporaryDirectory() as out:
            rows = {'c1': {'scored': True, 'correct': True, 'f1': None, 'answer': 'a.py:1', 'calls': 4, 'well_formed': 4, 'elapsed_s': 10},
                    'w1': {'scored': False, 'error': 'HTTP 500', 'elapsed_s': 1}}
            seen = self.run_research(out, rows, arms=('none', 'sflo'))
            self.assertEqual(seen, [('m1', 'c1', False), ('m1', 'w1', False), ('m1', 'c1', True), ('m1', 'w1', True)])
            rows['w1'] = {'scored': True, 'correct': False, 'f1': None, 'answer': '0.1', 'calls': 2, 'well_formed': 1, 'elapsed_s': 20}
            seen = self.run_research(out, rows)
            summary = rolebench.summarize(Path(out))['researcher']['m1']['none']
            rolebench.report(Path(out))
            report = (Path(out) / 'report.md').read_text()
        self.assertEqual(seen, [('m1', 'w1', False)])  # only the unscored item is asked again
        self.assertEqual((summary['items'], summary['correct'], summary['well_formed'], summary['by_kind']),
                         (2, 1, 0.833, {'definition': '1/1', 'pypi': '0/1'}))
        self.assertIn('| m1 | none | 2 | 1 | 2 | None | 0.833 | 0 | 0 |', report)


class OrchestratorTests(unittest.TestCase):
    def test_each_item_with_its_own_snapshot_and_the_orchestrator_skill_then_a_report(self):
        items = [{'id': 'a__1', 'question': 'q', 'gold_files': ['a.py'], 'gold_functions': ['f']}]
        seen = []

        def row(client, config, item, snapshot, skill):
            seen.append((item['id'], snapshot, 'ROLE SKILL' in skill))
            return {'id': item['id'], 'scored': True, 'file_recall': 1.0, 'file_precision': 0.5, 'function_recall': 1.0,
                    'steps': 3, 'calls': 5, 'well_formed': 5, 'malformed': False, 'elapsed_s': 30}
        with tempfile.TemporaryDirectory() as out:
            with patch.object(rolebench, 'code_revision', return_value='c1'), \
                    patch.object(rolebench, 'preflight', side_effect=lambda config: None), \
                    patch.object(rolebench.plan, 'load', return_value=({'a__1': '/snap/a__1'}, items)), \
                    patch.object(rolebench.plan, 'plan_row', side_effect=row):
                rolebench.run_orchestrator(Path('/items'), Path(out), BASE, REGISTRY, ['m1'], ['none', 'sflo'])
            rolebench.report(Path(out))
            report = (Path(out) / 'report.md').read_text()
        self.assertEqual(seen, [('a__1', '/snap/a__1', False), ('a__1', '/snap/a__1', True)])
        self.assertIn('| m1 | sflo | 1 | 1.0 | 0.5 | 1.0 | None | 1 | 1 | 3 | 1.0 | 0 | 0 | 0 | 0 | 30 |', report)


class CheckpointTests(unittest.TestCase):
    """GPU lease (unit 28): every item starts with a checkpoint, so a stricter request waits at most one item."""

    def test_each_coder_item_is_preceded_by_a_checkpoint(self):
        events = []
        with tempfile.TemporaryDirectory() as out, \
                patch.object(rolebench, 'code_revision', return_value='c1'), \
                patch.object(rolebench, 'preflight', side_effect=lambda config: None), \
                patch.object(rolebench, 'checkpoint', side_effect=lambda: events.append('cp')), \
                patch.object(rolebench, 'drive', side_effect=lambda bench, group, cell, config, commits: events.append(commits[0])):
            rolebench.run_coder(Path('/bench'), Path(out), BASE, REGISTRY, MANIFEST, ['m1'], ['none'], 'all', {})
        self.assertEqual(events, ['cp', 'a1', 'cp', 'a2', 'cp', 'a3', 'cp', 'b1'])

    def test_checkpoint_calls_gpu_lease_only_inside_a_lease(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            marker, fake = Path(tmp) / 'called', Path(tmp) / 'gpu-lease'
            fake.write_text(f'#!/bin/sh\necho "$@" >> {marker}\n')
            fake.chmod(0o755)
            with patch.dict(os.environ, {'GPU_LEASE_BIN': str(fake)}, clear=False):
                os.environ.pop('GPU_LEASE_ID', None)
                rolebench.checkpoint()
                self.assertFalse(marker.exists())
                with patch.dict(os.environ, {'GPU_LEASE_ID': 'abc'}):
                    rolebench.checkpoint()
            self.assertEqual(marker.read_text().split(), ['checkpoint'])

    def test_a_missing_gpu_lease_is_not_an_error(self):
        import os
        with patch.dict(os.environ, {'GPU_LEASE_ID': 'abc', 'GPU_LEASE_BIN': '/nonexistent/gpu-lease'}):
            rolebench.checkpoint()



if __name__ == '__main__':
    unittest.main()
