import json
import tempfile
import unittest
from pathlib import Path

from ops.apps import factory


class Remote:
    def __init__(self, stage_results):
        self.stage_results = list(stage_results)
        self.staged = []

    def stage(self, src, tests):
        self.staged.append(sorted(p.name for p in Path(src).iterdir()))
        ok = self.stage_results.pop(0)
        return ok, 'FAILED test_no_runs_away' if not ok else 'passed'

    def read_current(self, host):
        return None

    def upload(self, host, release, src):
        pass

    def switch(self, host, release):
        pass

    def public(self, host, tests):
        return True, 'passed'

    def smoke(self, host):
        return True

    def list_releases(self, host):
        return []


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.task = self.root / 'task'
        self.task.mkdir()
        (self.task / 'task.json').write_text(json.dumps({'repo': 'source', 'objective': 'Build the page.',
                                                       'checks': [['python', '-I', '/acceptance/check.py']]}))
        self.objectives = []

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, statuses):
        statuses = list(statuses)

        def run(task, config, state):
            self.objectives.append(json.loads(Path(task).read_text())['objective'])
            workspace = self.root / f'ws{len(self.objectives)}'
            (workspace / '.git').mkdir(parents=True)
            (workspace / 'index.html').write_text('<p>x</p>')
            (workspace / 'app.js').write_text('x()')
            (workspace / 'README.md').write_text('# x')
            (workspace / '.git' / 'HEAD').write_text('ref')
            return statuses.pop(0), workspace, f'run{len(self.objectives)}'
        return run

    def build(self, statuses, stage_results, rounds=3):
        remote = Remote(stage_results)
        original = factory.ship.LOG
        factory.ship.LOG = self.root / 'deploys.jsonl'
        try:
            result = factory.build('date', self.task, self.root, self.root / 'c.json', self.root / 'state', rounds, False,
                                   remote=remote, runner=self.runner(statuses))
        finally:
            factory.ship.LOG = original
        return result, remote

    def test_a_failed_browser_test_becomes_the_next_rounds_repair_note(self):
        result, remote = self.build(['accepted', 'accepted'], [False, True])
        self.assertEqual(result['status'], 'live')
        self.assertNotIn('REPAIR NOTE', self.objectives[0])
        self.assertIn('REPAIR NOTE (round 1)', self.objectives[1])
        self.assertIn('FAILED test_no_runs_away', self.objectives[1])
        rounds = [json.loads(line) for line in (self.task / 'rounds.jsonl').read_text().splitlines()]
        self.assertEqual([r['result'] for r in rounds], ['ship failed', 'live'])

    def test_the_tasks_check_is_its_test_command_so_js_tests_do_not_trigger_unittest(self):
        self.build(['accepted'], [True])
        task = json.loads((self.task / 'task-round1.json').read_text())
        self.assertEqual(task['test_command'], ['python', '-I', '/acceptance/check.py'])

    def test_only_static_files_are_released(self):
        _, remote = self.build(['accepted'], [True])
        self.assertEqual(remote.staged[0], ['app.js', 'index.html'])

    def test_an_unaccepted_run_is_retried_without_shipping(self):
        result, remote = self.build(['repair_exhausted', 'accepted'], [True])
        self.assertEqual(result['status'], 'live')
        self.assertEqual(len(remote.staged), 1)
        self.assertEqual(self.objectives[0], self.objectives[1])

    def test_rounds_run_out(self):
        with self.assertRaises(SystemExit):
            self.build(['accepted', 'accepted'], [False, False], rounds=2)


if __name__ == '__main__':
    unittest.main()
