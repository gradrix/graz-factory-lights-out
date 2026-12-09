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
                         {'malformed': False, 'file_recall': 0.5, 'file_precision': 0.667, 'function_recall': 1.0, 'steps': 2})  # two spellings of table.py both count as right

    def test_malformed_plans_score_zero(self):
        for answer in (None, 'no plan', '{"steps": []}', '{"steps": ["a"]}', '{"step": [{}]}'):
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


if __name__ == '__main__':
    unittest.main()
