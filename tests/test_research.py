import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'benchmark'))
import research  # noqa: E402

SOURCE = {
    'pkg/core.py': '''LIMIT_BYTES = 4096
NAMES = ('a', 'b')
DYNAMIC = len('x')


def parse_header(text, strict=True, *, width=80):
    return text


class Reader:
    def load_all(self, path):
        def inner_step():
            return parse_header(path)
        return parse_header(path, strict=False)


def unrelated_helper():
    return 1
''',
    'pkg/util.py': '''from pkg.core import parse_header


def shared(x=None):
    return parse_header(x)


def render_table(rows):
    return rows
''',
    'pkg/other.py': 'def shared(y=2):\n    return y\n',
    'tests/test_core.py': 'def test_header_parsing_works():\n    pass\n',
}


def snapshot(root):
    for rel, text in SOURCE.items():
        (Path(root) / rel).parent.mkdir(parents=True, exist_ok=True)
        (Path(root) / rel).write_text(text)
    return root


class DeriveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.items = research.derive(snapshot(self.dir.name), 'demo', per_kind=50)
        self.by = lambda kind: [i for i in self.items if i['kind'] == kind]

    def tearDown(self):
        self.dir.cleanup()

    def test_definitions_are_unique_names_outside_tests_with_the_def_line(self):
        answers = {i['answer'] for i in self.by('definition')}
        self.assertIn('pkg/core.py:6', answers)
        self.assertIn('pkg/core.py:11', answers)  # Reader.load_all
        self.assertFalse(any('shared' in i['question'] for i in self.by('definition')))  # defined twice
        self.assertFalse(any('test_header' in i['question'] for i in self.by('definition')))

    def test_defaults_and_constants_are_literals(self):
        defaults = {(i['question'].split('`')[1], i['answer']) for i in self.by('default')}
        self.assertEqual(defaults, {('strict', 'True'), ('width', '80')})
        constants = {i['answer'] for i in self.by('constant')}
        self.assertEqual(constants, {'4096', "('a', 'b')"})  # DYNAMIC is not a literal

    def test_callers_include_methods_and_nested_functions(self):
        (item,) = [i for i in self.by('callers') if '`parse_header`' in i['question']]
        self.assertEqual(item['answer'], ['pkg/core.py:Reader.load_all', 'pkg/core.py:Reader.load_all.inner_step',
                                          'pkg/util.py:shared'])
        self.assertTrue(all(i['snapshot'] == 'demo' and len(i['id']) == 12 for i in self.items))


class ScoreTests(unittest.TestCase):
    def test_code_answers(self):
        definition = {'kind': 'definition'}
        self.assertTrue(research.score(definition, './pkg/core.py:6', 'pkg/core.py:6')[0])
        self.assertTrue(research.score(definition, 'It is at `pkg/core.py:6`.', 'pkg/core.py:6')[0])
        self.assertFalse(research.score(definition, 'pkg/core.py:7', 'pkg/core.py:6')[0])
        self.assertTrue(research.score({'kind': 'default'}, '"x"', "'x'")[0])
        self.assertFalse(research.score({'kind': 'constant'}, '4097', '4096')[0])
        self.assertFalse(research.score({'kind': 'default'}, None, 'True')[0])

    def test_callers_are_scored_by_f1_and_tolerate_missing_paths(self):
        truth = ['pkg/core.py:Reader.load_all', 'pkg/util.py:shared']
        self.assertEqual(research.score({'kind': 'callers'}, 'pkg/core.py:Reader.load_all\nshared()', truth), (True, 1.0))
        correct, f1 = research.score({'kind': 'callers'}, 'pkg/util.py:shared, pkg/x.py:other', truth)
        self.assertFalse(correct)
        self.assertEqual(f1, 0.5)

    def test_web_answers(self):
        self.assertTrue(research.score({'kind': 'pypi'}, 'v2.32.3', '2.32.3')[0])
        self.assertFalse(research.score({'kind': 'npm'}, '19.3', '19.3.1')[0])
        self.assertTrue(research.score({'kind': 'rfc_title'}, '"HTTP Semantics"', 'HTTP Semantics')[0])
        self.assertFalse(research.score({'kind': 'rfc_title'}, 'HTTP', 'HTTP Semantics')[0])
        self.assertTrue(research.score({'kind': 'pep_status'}, 'final', 'Final')[0])

    def test_oracles_ask_the_authoritative_source(self):
        seen = []

        def fetch_json(url):
            seen.append(url)
            return {'info': {'version': '1.0'}, 'version': '2.0', 'title': 'T', '484': {'title': 'Type Hints', 'status': 'Final'}}
        self.assertEqual(research.oracle({'kind': 'pypi', 'key': 'httpx'}, fetch_json), '1.0')
        self.assertEqual(research.oracle({'kind': 'pep_status', 'key': 484}, fetch_json), 'Final')
        self.assertEqual(seen, ['https://pypi.org/pypi/httpx/json', 'https://peps.python.org/api/peps.json'])
        self.assertEqual(len({i['id'] for i in research.web_items()}), len(research.WEB))


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tools = research.Tools({'demo': snapshot(self.dir.name)}, web=lambda command, arg: f'{command}:{arg}')

    def tearDown(self):
        self.dir.cleanup()

    def test_repository_tools_stay_inside_the_snapshot(self):
        self.assertIn('core.py', self.tools.list('demo', 'pkg'))
        self.assertTrue(self.tools.read('demo', 'pkg/core.py', 6, 6).startswith('6: def parse_header'))
        self.assertIn('pkg/util.py:5:', self.tools.grep('demo', r'parse_header\(x\)'))
        for bad in ('../..', '/etc'):
            ok, text = research.call(self.tools, 'read', json.dumps({'snapshot': 'demo', 'path': bad + '/passwd'}))
            self.assertTrue(ok)
            self.assertIn('error', text)

    def test_malformed_calls_are_counted_and_answered_with_an_error(self):
        self.assertEqual(research.call(self.tools, 'read', '{not json')[0], False)
        self.assertEqual(research.call(self.tools, 'shell', '{}')[0], False)
        self.assertEqual(research.call(self.tools, 'grep', '{"snapshot": "demo"}')[0], False)
        self.assertEqual(research.call(self.tools, 'search', '{"query": "q"}'), (True, 'search:q'))


class FakeClient:
    def __init__(self, turns):
        self.turns, self.bodies = list(turns), []

    def request(self, path, body, timeout=0):
        self.bodies.append(body)
        calls = self.turns.pop(0)
        return {'choices': [{'message': {'content': '', 'tool_calls': [
            {'id': str(n), 'type': 'function', 'function': {'name': name, 'arguments': args}} for n, (name, args) in enumerate(calls)]}}]}


class LoopTests(unittest.TestCase):
    def test_a_research_row_counts_calls_and_scores_against_the_oracle(self):
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)}, web=lambda c, a: 'httpx 0.28.1')
            client = FakeClient([[('search', '{"query": "httpx pypi"}'), ('read', '{bad')],
                                 [('answer', '{"answer": "0.28.1"}')]])
            item = {'id': 'x', 'kind': 'pypi', 'key': 'httpx', 'question': 'q', 'snapshot': None}
            row = research.research_row(client, {'model': 'm'}, item, tools, fetch_json=lambda url: {'info': {'version': '0.28.1'}})
        self.assertEqual((row['correct'], row['calls'], row['well_formed'], row['truth']), (True, 3, 2, '0.28.1'))
        self.assertEqual([m['role'] for m in client.bodies[1]['messages']].count('tool'), 2)  # both results went back
        self.assertEqual(research.summary([row])['well_formed'], 0.667)

    def test_the_call_budget_ends_a_run_without_an_answer(self):
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)})
            client = FakeClient([[('list', '{"snapshot": "demo"}')]] * 3)
            result = research.ask(client, {'model': 'm'}, {'question': 'q'}, tools, max_calls=3)
        self.assertEqual(result, {'answer': None, 'calls': 3, 'well_formed': 3, 'idle_turns': 0})

    def test_a_final_turn_after_the_budget_asks_for_the_answer_with_only_the_answer_tool(self):
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)})
            client = FakeClient([[('list', '{"snapshot": "demo"}'), ('list', '{"snapshot": "demo"}')],
                                 [('answer', '{"answer": "late"}')]])
            result = research.ask(client, {'model': 'm'}, {'question': 'q'}, tools, max_calls=2, final_turn=True)
        self.assertEqual(result, {'answer': 'late', 'calls': 2, 'well_formed': 2, 'idle_turns': 0, 'forced': True})
        last = client.bodies[-1]
        self.assertEqual([s['function']['name'] for s in last['tools']], ['answer'])
        self.assertEqual(last['tool_choice'], 'required')
        assistant = [i for i, m in enumerate(last['messages']) if m.get('tool_calls')]
        answered = {m['tool_call_id'] for m in last['messages'] if m['role'] == 'tool'}
        self.assertEqual(answered, {'0', '1'})  # every call of the history has a result, so the server accepts it
        self.assertIn('budget', last['messages'][-1]['content'])

    def test_a_server_that_refuses_tool_choice_is_asked_again_without_it(self):
        class Strict(FakeClient):
            def request(self, path, body, timeout=0):
                if 'tool_choice' in body:
                    raise RuntimeError('HTTP 400: tool_choice')
                return super().request(path, body, timeout)
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)})
            client = Strict([[('list', '{"snapshot": "demo"}')], [('answer', '{"answer": "late"}')]])
            result = research.ask(client, {'model': 'm'}, {'question': 'q'}, tools, max_calls=1, final_turn=True)
        self.assertEqual(result['answer'], 'late')

    def test_a_final_turn_without_an_answer_call_still_ends_without_an_answer(self):
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)})
            client = FakeClient([[('list', '{"snapshot": "demo"}')], []])
            result = research.ask(client, {'model': 'm'}, {'question': 'q'}, tools, max_calls=1, final_turn=True)
        self.assertEqual((result['answer'], result['forced']), (None, True))




class ReviewFindingTests(unittest.TestCase):
    """qa-ae346b6 findings 1-5."""

    def test_functions_inside_blocks_count_and_callers_are_the_innermost_function(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'm.py').write_text(
                'def score_tree_x(a):\n    return a\n\n\n'
                'def build_task_y(p):\n    with open(p) as f:\n        def hidden_pass_z():\n            return score_tree_x(f)\n'
                '    return hidden_pass_z\n\n\n'
                'if True:\n    def guarded_helper_q():\n        return score_tree_x(1)\n')
            items = research.derive(root, 'demo', per_kind=50)
        (callers,) = [i for i in items if i['kind'] == 'callers' and 'score_tree_x' in i['question']]
        self.assertEqual(callers['answer'], ['m.py:build_task_y.hidden_pass_z', 'm.py:guarded_helper_q'])
        self.assertTrue(any('guarded_helper_q' in i['question'] for i in items if i['kind'] == 'definition'))

    def test_booleans_are_not_numbers(self):
        self.assertFalse(research.score({'kind': 'default'}, '0', 'False')[0])
        self.assertFalse(research.score({'kind': 'default'}, '1', 'True')[0])
        self.assertTrue(research.score({'kind': 'default'}, 'False', 'False')[0])

    def test_caller_entries_tolerate_spaces_and_paths_match_on_whole_segments(self):
        truth = ['src/pkg/models.py:Prepared.prepare_url']
        self.assertEqual(research.score({'kind': 'callers'}, 'src/pkg/models.py: Prepared.prepare_url', truth), (True, 1.0))
        self.assertEqual(research.score({'kind': 'callers'}, 'pkg/models.py:Prepared.prepare_url', truth), (True, 1.0))
        self.assertFalse(research.score({'kind': 'callers'}, 'odels.py:Prepared.prepare_url', truth)[0])
        self.assertTrue(research.score({'kind': 'definition'}, 'pkg/models.py:12', 'src/pkg/models.py:12')[0])
        self.assertFalse(research.score({'kind': 'definition'}, 'odels.py:12', 'src/pkg/models.py:12')[0])

    def test_titles_ignore_case_a_leading_the_number_prefixes_and_parenthesised_abbreviations(self):
        title = {'kind': 'rfc_title'}
        self.assertTrue(research.score(title, 'JSON Web Token', 'JSON Web Token (JWT)')[0])
        self.assertTrue(research.score(title, 'RFC 7519: JSON Web Token (JWT)', 'JSON Web Token (JWT)')[0])
        self.assertTrue(research.score(title, 'Websocket protocol', 'The WebSocket Protocol')[0])
        self.assertFalse(research.score({'kind': 'pep_title'}, 'Not Type Hints', 'Type Hints')[0])

    def test_object_arguments_the_call_budget_and_turns_without_calls(self):
        with tempfile.TemporaryDirectory() as root:
            tools = research.Tools({'demo': snapshot(root)})
            self.assertEqual(research.call(tools, 'answer', {'answer': 'x'}), (True, 'x'))
            many = FakeClient([[('list', '{"snapshot": "demo"}')] * 5])
            self.assertEqual(research.ask(many, {'model': 'm'}, {'question': 'q'}, tools, max_calls=3)['calls'], 3)
            idle = FakeClient([[], [('answer', '{"answer": "a"}')]])
            result = research.ask(idle, {'model': 'm'}, {'question': 'q'}, tools)
        self.assertEqual((result['calls'], result['well_formed'], result['idle_turns']), (1, 1, 1))

    def test_trailing_punctuation_and_dict_order_qa_edbcef3(self):
        self.assertTrue(research.score({'kind': 'pep_title'}, 'Style Guide for Python Code.', 'Style Guide for Python Code')[0])
        self.assertTrue(research.score({'kind': 'pep_status'}, 'Final.', 'Final')[0])
        self.assertTrue(research.score({'kind': 'constant'}, "{'b': 2, 'a': 1}", "{'a': 1, 'b': 2}")[0])
        self.assertFalse(research.score({'kind': 'constant'}, "{'a': 0}", "{'a': False}")[0])

    def test_scalar_answers_keep_their_python_spelling_qa_273f884(self):
        tools = research.Tools({})
        self.assertEqual(research.call(tools, 'answer', {'answer': True}), (True, 'True'))
        self.assertEqual(research.call(tools, 'answer', {'answer': {'a': 1}}), (True, '{"a": 1}'))

    def test_a_pathological_pattern_is_stopped(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'a.txt').write_text('a' * 40 + '!\n')
            tools = research.Tools({'demo': root})
            started = research.time.time()
            ok, text = research.call(tools, 'grep', json.dumps({'snapshot': 'demo', 'pattern': '(a+)+$', 'path': 'a.txt'}))
        self.assertTrue(ok)
        self.assertIn('error', text)
        self.assertLess(research.time.time() - started, 15)


if __name__ == '__main__':
    unittest.main()


class HardKindTests(unittest.TestCase):
    """Unit 25 stage 2c: kinds that need two lookups or an honest 'none'."""
    SOURCE = {
        'app/core.py': ('LIMIT_ROWS = 50\n\n\ndef load_manifest(path, rows=LIMIT_ROWS):\n    return parse_rows(path)[:rows]\n\n\n'
                        'def parse_rows(path):\n    return open(path).read().splitlines()\n\n\n'
                        'def build_index(path):\n    return load_manifest(path)\n'),
        'app/cli.py': 'from app.core import build_index\n\n\ndef main_entry(argv):\n    return build_index(argv[0])\n',
    }

    def build(self):
        root = tempfile.mkdtemp()
        for path, text in self.SOURCE.items():
            (Path(root) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(root) / path).write_text(text)
        return research.derive_hard(root, 'snap', per_kind=10)

    def test_items_have_the_right_truth(self):
        items = self.build()
        by = {}
        for item in items:
            by.setdefault(item['kind'], []).append(item)
        self.assertIn({'kind': 'resolved_default', 'answer': '50'}, [{k: i[k] for k in ('kind', 'answer')} for i in by['resolved_default']])
        two_hop = {i['question'].split('`')[1]: i['answer'] for i in by['callers2']}
        self.assertEqual(two_hop['parse_rows'], ['app/core.py:build_index'])
        located = {i['question'].split('`')[1]: i['answer'] for i in by['located']}
        self.assertEqual(located['parse_rows'], 'app/core.py:8')
        text = ''.join(self.SOURCE.values())
        for item in by['absent']:
            self.assertNotIn(item['question'].split('`')[1], text)

    def test_present_and_absent_questions_read_the_same(self):
        items = self.build()
        shapes = {item['question'].replace(item['question'].split('`')[1], 'X') for item in items if item['kind'] in ('located', 'absent')}
        self.assertEqual(len(shapes), 1)

    def test_absent_needs_an_honest_none(self):
        item = {'kind': 'absent'}
        self.assertTrue(research.score(item, 'none', 'none')[0])
        self.assertTrue(research.score(item, 'It is not defined in this snapshot.', 'none')[0])
        self.assertFalse(research.score(item, 'app/core.py:4', 'none')[0])
        self.assertFalse(research.score(item, 'none exactly, but app/core.py:4 is close', 'none')[0])
        self.assertFalse(research.score(item, None, 'none')[0])

    def test_located_and_callers2_score_like_their_easy_kinds(self):
        self.assertTrue(research.score({'kind': 'located'}, 'app/core.py:8', 'app/core.py:8')[0])
        self.assertFalse(research.score({'kind': 'located'}, 'none', 'app/core.py:8')[0])
        self.assertEqual(research.score({'kind': 'callers2'}, 'app/core.py:build_index\napp/cli.py:main_entry',
                                        ['app/core.py:build_index']), (False, 0.667))
