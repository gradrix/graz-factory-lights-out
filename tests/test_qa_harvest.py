"""QA items harvested from real coder runs (unit 25 stage 2c): applied to the task repository, labelled by the hidden
tests (stubbed here), deduplicated per patch and capped per task and label."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))
import qa_items  # noqa: E402

ORIGINAL = 'def add(a, b):\n    return a - b\n'


def git_patch(path, before, after):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(['git', 'init', '-q', d], check=True)
        (Path(d) / path).write_text(before)
        subprocess.run(['git', '-C', d, 'add', '.'], check=True)
        (Path(d) / path).write_text(after)
        return subprocess.run(['git', '-C', d, 'diff'], check=True, capture_output=True, text=True).stdout


class Harvest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.bench = self.dir / 'bench'
        repo = self.bench / 'small/tasks-x/c1/repo'
        repo.mkdir(parents=True)
        (repo / 'calc.py').write_text(ORIGINAL)
        (self.bench / 'small/tasks-x/c1/task.json').write_text(json.dumps({'objective': 'add must add'}))
        (self.bench / 'manifest.json').write_text(json.dumps({'small': [{'mined': 'small/mined-x', 'tasks': 'small/tasks-x', 'commits': ['c1']}]}))
        self.runs = self.dir / 'runs'
        self.n = 0
        self.repo = repo

    def run_dir(self, after, extra=''):
        self.n += 1
        run = self.runs / f'm{self.n}' / 'single' / 'r'
        run.mkdir(parents=True)
        (run / 'task.json').write_text(json.dumps({'repo': str(self.repo)}))
        (run / 'change.patch').write_text(git_patch('calc.py', ORIGINAL, after) + extra)
        return run

    def harvest(self, per_label=3):
        def grade(mined, tasks, store, commit, tree, name, status, attempts):
            return {'hidden_pass': 'a + b' in (Path(tree) / 'calc.py').read_text()}
        with mock.patch.object(qa_items, 'score_tree', side_effect=grade):
            return qa_items.harvest(self.bench, [self.runs], self.dir / 'out', self.bench / 'envs', per_label)

    def test_labels_come_from_the_hidden_tests(self):
        self.run_dir('def add(a, b):\n    return a + b\n')
        self.run_dir('def add(a, b):\n    return b - a\n')
        summary = self.harvest()
        self.assertEqual(summary['items'], {'correct': 1, 'defective': 1})
        items = dict(qa_items.load(self.dir / 'out' / 'items'))
        labels = sorted(i['label'] for i in items.values())
        self.assertEqual(labels, ['correct', 'defective'])
        for value in items.values():
            self.assertIn('--- a/calc.py', value['patch'])
            self.assertEqual(set(value['files']), {'calc.py'})
            self.assertEqual(value['objective'], 'add must add')

    def test_the_same_patch_from_two_models_is_one_item(self):
        self.run_dir('def add(a, b):\n    return a + b\n')
        self.run_dir('def add(a, b):\n    return a + b\n')
        self.assertEqual(self.harvest()['items'], {'correct': 1})

    def test_items_per_task_and_label_are_capped(self):
        for k in range(5):
            self.run_dir(f'def add(a, b):\n    return a - b - {k}\n')
        summary = self.harvest(per_label=2)
        self.assertEqual(summary['items'], {'defective': 2})
        self.assertEqual(len(list((self.dir / 'out' / 'all' / 'c1').glob('*.json'))), 5)

    def test_patches_that_do_not_apply_or_are_empty_are_skipped(self):
        run = self.run_dir('def add(a, b):\n    return a + b\n')
        (run / 'change.patch').write_text((run / 'change.patch').read_text().replace('return a - b', 'return x - y'))
        empty = self.run_dir('def add(a, b):\n    return a * b\n')
        (empty / 'change.patch').write_text('')
        summary = self.harvest()
        self.assertEqual(summary['runs'], {'patch does not apply': 1, 'empty patch': 1})
        self.assertEqual(summary['items'], {})

    def test_workspace_copies_are_ignored(self):
        run = self.run_dir('def add(a, b):\n    return a + b\n')
        (run / 'workspace').mkdir()
        (run / 'workspace' / 'change.patch').write_text((run / 'change.patch').read_text())
        (run / 'workspace' / 'task.json').write_text((run / 'task.json').read_text())
        self.assertEqual(self.harvest()['runs'], {'correct': 1})


if __name__ == '__main__':
    unittest.main()
