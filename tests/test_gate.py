import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops.benchmark import gate


def row(commit, delivered, false_accept=False, scored=True, elapsed=100):
    return {'commit': commit, 'arm': 'single', 'scored': scored, 'delivered': delivered, 'false_accept': false_accept,
            'factory_status': 'accepted' if delivered or false_accept else 'exhausted', 'elapsed_s': elapsed}


class ModelGateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.gates = json.loads(gate.GATES.read_text())

    def write(self, suite, found):
        (self.out / suite).mkdir(parents=True, exist_ok=True)
        (self.out / suite / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in found))

    def test_each_task_is_preceded_by_a_gpu_checkpoint(self):
        bench, events = self.out / 'bench', []
        bench.mkdir()
        (bench / 'manifest.json').write_text(json.dumps({'small': [{'commits': ['s1', 's2']}], 'features': [{'commits': ['a', 'b']}, {'commits': ['c']}]}))
        with patch.object(gate, 'served_model', return_value={'id': 'm'}), patch.object(gate, 'checkpoint', side_effect=lambda: events.append('cp')), \
                patch.object(gate, 'drive', side_effect=lambda b, group, out, config, commits, arm: events.append((out.name, commits))):
            gate.run(bench, self.out / 'out', self.out / 'config.json', ['small', 'features'])
        self.assertEqual(events, ['cp', ('small', ['s1']), 'cp', ('small', ['s2']), 'cp', ('features', ['a']),
                                  'cp', ('features', ['b']), 'cp', ('features', ['c'])])

    def test_summary_counts_the_last_row_of_a_resumed_task(self):
        self.write('features', [row('a', False, scored=False), row('a', True, elapsed=300), row('b', False, True, elapsed=100)])
        found = gate.summarize(self.out)['features']
        self.assertEqual((found['delivered'], found['false_accepts'], found['of'], found['unscored']), (1, 1, 2, 0))
        self.assertEqual(found['tasks'], {'a': 'delivered', 'b': 'false accept'})
        self.assertEqual(found['median_s'], 200)

    def test_gates_pass_fail_borderline_and_incomplete(self):
        expected = {'small': 16, 'features': 6, 'tests': 3}
        summary = {'small': {'delivered': 15, 'false_accepts': 0, 'of': 16, 'unscored': 0},
                   'features': {'delivered': 3, 'false_accepts': 1, 'of': 6, 'unscored': 0},
                   'tests': {'accepted': 0, 'of': 3}}
        verdicts = {r['id']: r['verdict'] for r in gate.verdicts(summary, self.gates, expected)}
        self.assertEqual(verdicts, {'adopt': 'pass', 'features': 'borderline', 'tests': 'fail'})
        summary['features'] = {'delivered': 6, 'false_accepts': 3, 'of': 6, 'unscored': 0}
        summary['small']['of'] = 15
        verdicts = {r['id']: r['verdict'] for r in gate.verdicts(summary, self.gates, expected)}
        self.assertEqual((verdicts['adopt'], verdicts['features']), ('incomplete', 'fail'))

    def test_report_reads_the_overnight_queue_and_writes_both_files(self):
        self.write('small', [row(str(i), i < 14, i == 14) for i in range(16)])
        (self.out / 'tests' / 'queue').mkdir(parents=True)
        (self.out / 'tests' / 'queue' / 'queue.json').write_text(json.dumps(
            {'done': {'m1.py': {'status': 'accepted'}, 'm2.py': {'status': 'accepted'}, 'm3.py': {'status': 'exhausted'}}}))
        (self.out / 'model.json').write_text(json.dumps({'id': 'flash-next-coder', 'weights': ['new.gguf'], 'code': 'abc'}))
        with patch('builtins.print'):
            results = {r['id']: r['verdict'] for r in gate.report(self.out)}
        self.assertEqual(results, {'adopt': 'pass', 'features': 'incomplete', 'tests': 'pass'})
        self.assertIn('| small | 14/16 delivered, 1 false accepts (median 100 s) | 14/16 delivered, 1 false accepts |',
                      (self.out / 'report.md').read_text())
        self.assertEqual(json.loads((self.out / 'summary.json').read_text())['summary']['tests']['accepted'], 2)

    def test_report_lists_tasks_whose_outcome_changed_from_the_baseline(self):
        tasks = dict(self.gates['baseline']['small']['tasks'], **{'3612b5f': 'delivered', '0937b55': 'false accept'})
        self.write('small', [row(commit, outcome == 'delivered', outcome == 'false accept') for commit, outcome in tasks.items()])
        with patch('builtins.print'):
            gate.report(self.out)
        text = (self.out / 'report.md').read_text()
        self.assertIn('| small | 0937b55 | delivered | false accept |', text)
        self.assertIn('| small | 3612b5f | exhausted | delivered |', text)
        self.assertNotIn('| small | 8331398 |', text)
        self.assertIn('| features | e7d7f18 | exhausted | not run |', text)

    def test_an_out_directory_belongs_to_one_model_profile_and_code(self):
        model = {'id': 'flash-next-coder', 'weights': ['old.gguf'], 'runtime': 'r', 'context': 98304, 'cache': 'q4_0'}
        with patch.dict('os.environ', {'GFLO_CODE': 'abc'}):
            gate.claim(self.out, model)
            gate.claim(self.out, dict(model))
            for change in ({'weights': ['new.gguf']}, {'context': 131072}):
                with self.assertRaises(SystemExit):
                    gate.claim(self.out, dict(model, **change))
        with patch.dict('os.environ', {'GFLO_CODE': 'def'}), self.assertRaises(SystemExit):
            gate.claim(self.out, model)

    def test_tests_suite_counts_only_finished_modules(self):
        (self.out / 'tests' / 'queue').mkdir(parents=True)
        (self.out / 'tests' / 'queue' / 'queue.json').write_text(json.dumps({'done': {
            'a.py': {'status': 'accepted'}, 'b.py': {'status': 'interrupted', 'detail': 'Local model HTTP 400: exceeds context'},
            'c.py': {'status': 'interrupted', 'detail': 'Connection refused'}}}))
        found = gate.summarize(self.out)['tests']
        self.assertEqual((found['accepted'], found['of'], found['unscored']), (1, 2, 1))
        self.assertEqual(gate.verdicts({'tests': found}, self.gates, {'tests': 3})[-1]['verdict'], 'incomplete')

    def test_final_statuses_match_the_overnight_queue(self):
        from gflo.overnight import FINAL
        self.assertEqual(gate.FINAL, FINAL)


if __name__ == '__main__':
    unittest.main()
