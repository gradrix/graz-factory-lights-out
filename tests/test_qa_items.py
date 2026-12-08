import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'benchmark'))
import qa_items  # noqa: E402

BASE = 'def clamp(x, low, high):\n    return x\n\n\ndef keep(a):\n    return a > 0\n'
AFTER = ('def clamp(x, low, high):\n    if x < low:\n        return low\n    return min(x, high)\n\n\n'
         'def keep(a):\n    return a > 0\n')


class ChangedLinesTests(unittest.TestCase):
    def test_lines_added_or_changed_by_the_commit(self):
        self.assertEqual(qa_items.changed_lines(BASE, AFTER), {2, 3, 4})


class LocalMutantTests(unittest.TestCase):
    def test_mutants_touch_only_one_changed_line_and_change_behaviour(self):
        found = qa_items.local_mutants(AFTER, {2, 3, 4})
        self.assertTrue(found)
        for mutant in found:
            before, after = AFTER.splitlines(), mutant['source'].splitlines()
            differing = [i + 1 for i, (a, b) in enumerate(zip(before, after)) if a != b]
            self.assertEqual(differing, [mutant['line']])
            self.assertIn(mutant['line'], {2, 3, 4})
            self.assertNotEqual(ast.dump(ast.parse(mutant['source'])), ast.dump(ast.parse(AFTER)))
        self.assertNotIn(8, [m['line'] for m in found])  # keep() was not changed by the commit

    def test_precedence_is_kept_when_an_operator_is_swapped(self):
        source = 'def f(a, b, c):\n    return c * (a + b) and not (a or b)\n'
        expected = {ast.dump(qa_items.apply(ast.parse(source), site)) for site in qa_items.mutation_sites(ast.parse(source))}
        found = qa_items.local_mutants(source, {2})
        self.assertEqual(len(found), len(expected))
        for mutant in found:  # the in-place text edit parses to exactly the tree the shared operator produces
            self.assertIn(ast.dump(ast.parse(mutant['source'])), expected)

    def test_non_ascii_text_before_the_site_keeps_offsets_right(self):
        source = 'def f(x):\n    return ("ž", x > 1)\n'
        kinds = {m['kind']: m['source'] for m in qa_items.local_mutants(source, {2})}
        self.assertIn('"ž"', kinds['compare'])
        self.assertIn('("ž", (x >= 1))', kinds['compare'])


class ItemTests(unittest.TestCase):
    def test_patch_shows_only_source_changes_and_files_carry_full_text(self):
        item = qa_items.item('a1', 'Fix clamp.', {'calc.py': BASE}, {'calc.py': AFTER}, 'correct')
        self.assertIn('+    if x < low:', item['patch'])
        self.assertEqual(item['files'], {'calc.py': AFTER})
        self.assertEqual(item['label'], 'correct')


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.bench = root / 'bench'
        mined = self.bench / 'small/mined-x/a1'
        (mined / 'base').mkdir(parents=True)  # mined trees start at the task's subdir
        (mined / 'commit').mkdir(parents=True)
        (mined / 'base/calc.py').write_text(BASE)
        (mined / 'commit/calc.py').write_text(AFTER)
        (mined / 'record.json').write_text(json.dumps({'subdir': 'svc', 'source_files': ['calc.py']}))
        task = self.bench / 'small/tasks-x/a1'
        (task / 'repo').mkdir(parents=True)
        (task / 'repo/calc.py').write_text(BASE)
        (task / 'task.json').write_text(json.dumps({'objective': 'Fix clamp.'}))
        (self.bench / 'manifest.json').write_text(json.dumps(
            {'small': [{'tasks': 'small/tasks-x', 'mined': 'small/mined-x', 'commits': ['a1']}]}))
        self.out = root / 'items'

    def tearDown(self):
        self.tmp.cleanup()

    def fake_score(self, results):
        def score(mined, tasks, store, commit, tree, name, status, attempts):
            source = (Path(tree) / 'calc.py').read_text()
            return {'hidden_pass': results(source)}
        return score

    def test_reference_and_failing_mutants_are_kept_surviving_mutants_are_not(self):
        seen = []

        def results(source):
            seen.append(source)
            return source == AFTER or len(seen) == 2  # the first mutant tried survives
        with patch.object(qa_items, 'score_tree', side_effect=self.fake_score(results)):
            counts = qa_items.build(self.bench, self.out, Path('/store'), per_task=2, tries=6)
        self.assertEqual(counts['a1'], {'correct': 1, 'defective': 2, 'tried': 3})
        labels = sorted(json.loads(p.read_text())['label'] for p in (self.out / 'a1').glob('*.json')
                        if p.name != 'done.json')
        self.assertEqual(labels, ['correct', 'defective', 'defective'])
        defective = [json.loads(p.read_text()) for p in (self.out / 'a1').glob('mut-*.json')]
        self.assertTrue(all(d['mutation']['path'] == 'calc.py' for d in defective))

    def test_a_task_whose_reference_fails_its_hidden_tests_is_skipped(self):
        with patch.object(qa_items, 'score_tree', side_effect=self.fake_score(lambda source: False)):
            counts = qa_items.build(self.bench, self.out, Path('/store'))
        self.assertEqual(counts['a1'], {'skipped': 'reference fails its hidden tests'})
        self.assertFalse(list((self.out / 'a1').glob('*-*.json')))

    def test_source_files_missing_from_the_mined_trees_stop_the_build(self):
        (self.bench / 'small/mined-x/a1/commit/calc.py').unlink()
        (self.bench / 'small/mined-x/a1/base/calc.py').unlink()
        with patch.object(qa_items, 'score_tree') as scored, self.assertRaises(SystemExit):
            qa_items.build(self.bench, self.out, Path('/store'))
        scored.assert_not_called()

    def test_a_built_task_is_not_rebuilt(self):
        with patch.object(qa_items, 'score_tree', side_effect=self.fake_score(lambda source: source == AFTER)) as scored:
            qa_items.build(self.bench, self.out, Path('/store'))
            calls = scored.call_count
            qa_items.build(self.bench, self.out, Path('/store'))
        self.assertEqual(scored.call_count, calls)


if __name__ == '__main__':
    unittest.main()
