import json
import tempfile
import unittest
from pathlib import Path

from ops.skilllab.census import census


class Census(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cell = self.root / 'runs' / 'screen'
        self.cell.mkdir(parents=True)
        (self.root / 'lists').mkdir()
        (self.root / 'lists/tasks').write_text('private-task\n')
        (self.cell / 'cell.json').write_text(json.dumps(
            dict(tasks='/old/lists/tasks', arm='none', k=3)))
        self.rows = [dict(task='suite/private-task', trial=f'secret{i}', arm='none',
                          score=i/2, reward_valid=True, passed=i == 2, skill_opened=False)
                     for i in range(3)]

    def report(self, rows):
        (self.cell / 'rows.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
        result = census(self.root)
        for word in ('private-task', 'secret'):
            self.assertNotIn(word, json.dumps(result))
        return result['cells']['screen']

    def test_positions(self):
        report = self.report(self.rows + self.rows[:1])
        self.assertEqual(report['duplicates'], 1)
        self.assertEqual(report['positions'], [0, .5, 1])
        self.assertEqual(report['varying'], 1)
        self.assertEqual(report['mean'], .5)

    def test_missing_and_invalid(self):
        report = self.report([self.rows[0], dict(self.rows[1], reward_valid=False)])
        self.assertEqual((report['missing'], report['invalid'], report['valid']), (1, 1, 1))
        self.assertIsNone(report['positions'])

    def test_conflict_and_overflow(self):
        for extra in [dict(self.rows[0], score=1), dict(self.rows[0], trial='extra')]:
            report = self.report(self.rows + [extra])
            self.assertIsNone(report['positions'])
            self.assertGreater(report['invalid'], 0)

    def test_legacy(self):
        (self.cell / "cell.json").unlink()
        self.assertIsNone(census(self.root)["cells"]["screen"]["scheduled"])

    def test_relative_root_with_external_schedule(self):
        from contextlib import chdir
        (self.root / 'lab').mkdir()
        (self.root / 'runs').rename(self.root / 'lab/runs')
        schedule = self.root / 'vllm-trial/20261215-1619/task.txt'
        schedule.parent.mkdir(parents=True)
        schedule.write_text('private-task\n')
        (self.root / 'lab/runs/screen/cell.json').write_text(json.dumps(
            dict(tasks=str(schedule), arm='none', k=3)))
        with chdir(self.root / 'lab'):
            self.assertEqual(census(Path('.'))['cells']['screen']['scheduled'], 3)
