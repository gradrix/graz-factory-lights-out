import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'benchmark'))
import plan  # noqa: E402

BASE = '''import os


class Table:
    def width(self):
        return 3

    def render(self, rows):
        out = []
        for row in rows:
            out.append(row)
        return out


def helper(x):
    return x + 1
'''
PATCH = '''diff --git a/pkg/table.py b/pkg/table.py
--- a/pkg/table.py
+++ b/pkg/table.py
@@ -8,6 +8,7 @@ class Table:
     def render(self, rows):
         out = []
         for row in rows:
-            out.append(row)
+            out.append(str(row))
+            out.append('')
         return out

@@ -15,2 +16,3 @@ def helper(x):
 def helper(x):
     return x + 1
+
diff --git a/docs/notes.txt b/docs/notes.txt
--- a/docs/notes.txt
+++ b/docs/notes.txt
@@ -1 +1 @@
-old
+new
\\ No newline at end of file
'''


class GoldTests(unittest.TestCase):
    def test_files_and_innermost_functions_of_changed_and_inserted_lines(self):
        files, functions = plan.gold(PATCH, lambda path: BASE if path == 'pkg/table.py' else None)
        self.assertEqual(files, ['docs/notes.txt', 'pkg/table.py'])
        self.assertEqual(functions, ['Table.render'])  # the trailing addition after helper's last line is not inside helper
        self.assertEqual(plan.changed_lines(PATCH)['pkg/table.py'], {11, 11.5, 16.5})

    def test_selection_is_fixed_mostly_hard_and_spread_over_repositories(self):
        configs = [{'instance_id': f'r{r}__{i}', 'repo': f'org/r{r}', 'difficulty': '1-4 hours' if i % 2 else '<15 min fix',
                    'patch': 'diff --git a/a.py b/a.py\n'} for r in range(6) for i in range(10)]
        chosen = plan.select(configs, 12)
        self.assertEqual(chosen, plan.select(list(reversed(configs)), 12))
        self.assertEqual(len(chosen), 12)
        self.assertEqual(sum(c['difficulty'] == '1-4 hours' for c in chosen), 8)
        self.assertLessEqual(max(sum(c['repo'] == f'org/r{r}' for c in chosen) for r in range(6)), 3)


ITEM = {'id': 'x', 'gold_files': ['src/pkg/table.py', 'src/pkg/util.py'], 'gold_functions': ['Table.render', 'helper']}


class ScoreTests(unittest.TestCase):
    def test_recall_precision_and_function_names_in_their_usual_spellings(self):
        answer = 'Here is the plan:\n```json\n' + json.dumps({'steps': [
            {'goal': 'g', 'files': ['pkg/table.py'], 'functions': ['render()']},
            {'goal': 'h', 'files': ['src/pkg/other.py', './src/pkg/table.py'], 'functions': ['src/pkg/util.py:helper']}]}) + '\n```'
        self.assertEqual(plan.score(ITEM, answer),
                         {'malformed': False, 'no_plan': False, 'file_recall': 0.5, 'file_precision': 0.667, 'function_recall': 1.0, 'function_precision': 1.0, 'steps': 2})  # two spellings of table.py both count as right


    def test_no_plan_is_not_a_malformed_plan(self):
        item = {'gold_files': ['a.py'], 'gold_functions': ['f']}
        self.assertEqual((plan.score(item, None)['no_plan'], plan.score(item, None)['malformed']), (True, False))
        self.assertEqual((plan.score(item, 'not json')['no_plan'], plan.score(item, 'not json')['malformed']), (False, True))
        rows = [dict(plan.score(item, None), scored=True, steps=0, calls=24, well_formed=24, elapsed_s=1, forced=True),
                dict(plan.score(item, '{"steps": [{"files": ["a.py"], "functions": ["f"]}]}'), scored=True, calls=24, well_formed=24, elapsed_s=1, forced=True),
                dict(plan.score(item, 'x'), scored=True, calls=3, well_formed=3, elapsed_s=1)]
        s = plan.summary(rows)
        self.assertEqual((s['no_plan'], s['malformed'], s['forced']), (1, 1, 2))
    def test_malformed_plans_score_zero(self):
        for answer in ('no plan', '{"steps": []}', '{"steps": ["a"]}', '{"step": [{}]}'):
            with self.subTest(answer=answer):
                self.assertEqual(plan.score(ITEM, answer)['malformed'], True)

    def test_partial_names_do_not_match(self):
        self.assertFalse(plan.function_match('nder', 'Table.render'))
        self.assertTrue(plan.function_match('Table.render', 'Table.render'))
        self.assertTrue(plan.function_match('pkg.table.Table.render', 'Table.render'))
        self.assertFalse(plan.function_match('Other.render2', 'Table.render'))


class FakeClient:
    def __init__(self, turns):
        self.turns = list(turns)

    def request(self, path, body, timeout=0):
        self.tools = [t['function']['name'] for t in body['tools']]
        name, args = self.turns.pop(0)
        return {'choices': [{'message': {'content': '', 'tool_calls': [{'id': '1', 'function': {'name': name, 'arguments': args}}]}}]}


class RowTests(unittest.TestCase):
    def test_the_planner_has_no_web_tools_and_the_row_is_scored(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'pkg').mkdir()
            (Path(root) / 'pkg' / 'table.py').write_text(BASE)
            answer = json.dumps({'steps': [{'goal': 'g', 'files': ['src/pkg/table.py', 'src/pkg/util.py'], 'functions': ['Table.render', 'helper']}]})
            client = FakeClient([('search', '{"query": "fix"}'), ('read', '{"snapshot": "x", "path": "pkg/table.py"}'),
                                 ('answer', json.dumps({'answer': answer}))])
            row = plan.plan_row(client, {'model': 'm'}, dict(ITEM, question='q'), root)
        self.assertNotIn('search', client.tools)
        self.assertEqual((row['calls'], row['well_formed'], row['file_recall'], row['function_recall']), (3, 2, 1.0, 1.0))
        self.assertEqual(plan.summary([row])['all_files'], 1)




class ReviewFindingTests(unittest.TestCase):
    """qa-03eccc1 findings."""

    def test_gold_comes_from_the_texts_when_the_patch_line_numbers_are_off(self):
        new = BASE.replace('            out.append(row)', '            out.append(str(row))')
        wrong = PATCH.replace('@@ -8,6 +8,7 @@', '@@ -4,6 +4,7 @@')  # stated lines off by four
        files, functions = plan.gold(wrong, lambda p: BASE if p == 'pkg/table.py' else None,
                                     lambda p: new if p == 'pkg/table.py' else None)
        self.assertEqual(functions, ['Table.render'])
        self.assertEqual(plan.text_changes(BASE, new), {11})
        self.assertEqual(plan.text_changes('a\nb\n', 'a\nx\nb\n'), {1.5})

    def test_decorators_belong_to_their_function(self):
        source = 'class A:\n    @property\n    def size(self):\n        return 1\n'
        self.assertEqual(plan.functions_at(source, {2}), {'A.size'})

    def test_listing_many_names_costs_function_precision_and_bare_dunders_need_a_class(self):
        item = {'gold_files': ['a.py'], 'gold_functions': ['Table.__init__', 'helper']}
        spray = json.dumps({'steps': [{'goal': 'g', 'files': ['a.py'], 'functions': ['__init__', 'helper', 'run', 'get', 'main']}]})
        result = plan.score(item, spray)
        self.assertEqual((result['function_recall'], result['function_precision']), (0.5, 0.2))
        self.assertEqual(plan.score(item, spray.replace('"__init__"', '"Table.__init__"'))['function_recall'], 1.0)

    def test_an_answer_sent_as_an_object_stays_json(self):
        plan_object = {'steps': [{'goal': 'g', 'files': ['a.py'], 'functions': []}]}
        ok, text = plan.research.call(plan.research.Tools({}), 'answer', {'answer': plan_object})
        self.assertTrue(ok)
        self.assertFalse(plan.score({'gold_files': ['a.py'], 'gold_functions': []}, text)['malformed'])

    def test_the_summary_says_how_many_items_have_gold_functions(self):
        rows = [{'scored': True, 'file_recall': 1.0, 'file_precision': 1.0, 'function_recall': None, 'function_precision': None,
                 'steps': 1, 'elapsed_s': 1}, {'scored': True, 'file_recall': 0.5, 'file_precision': 1.0, 'function_recall': 0.5,
                 'function_precision': 1.0, 'steps': 2, 'elapsed_s': 2}]
        self.assertEqual(plan.summary(rows)['function_items'], 1)


if __name__ == '__main__':
    unittest.main()
