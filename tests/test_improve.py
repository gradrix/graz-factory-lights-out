"""The factory improves itself (ops/factory/improve.py): recurring problems in its own runs become one bounded change
request on its own repository, which the issue loop builds into a pull request for the owner."""
import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'factory'))
import improve  # noqa: E402

GOOD = {'problem': 'Steps keep editing the frozen manifest.', 'key': 'frozen-manifest-edits', 'runs': ['/r/1', '/r/2'],
        'title': 'Tell steps the manifest is frozen', 'objective': 'Every step objective says manifests are fixed.',
        'acceptance': ['a test fails without the note']}


class Model:
    def __init__(self, answers):
        self.answers, self.payloads = list(answers), []

    def request(self, path, body, timeout=None):
        self.payloads.append(json.loads(body['messages'][1]['content']))
        answer = self.answers.pop(0)
        return {'choices': [{'message': {'content': json.dumps(answer)}, 'finish_reason': 'stop'}]}


class Forge:
    def __init__(self, open_issues=()):
        self.open, self.posted = list(open_issues), []

    def call(self, method, path, data=None):
        if method == 'GET' and 'labels?' in path:
            return [{'name': n, 'id': i} for i, n in enumerate(['factory', 'change', 'question', 'self-improvement'], 1)]
        if method == 'GET':
            return self.open
        self.posted.append((path, data))
        return {'html_url': 'https://forge/gflo/issues/9'}


class Improve(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'cfg.json').write_text('{"model": "qwen4-35b"}')
        self.ledger([{'run': '/r/0', 'outcome': 'delivered', 'repairs': []},
                     {'run': '/r/1', 'repo': 'o/a', 'issue': '1', 'outcome': 'stopped',
                      'failed_steps': {'s': {'acceptance': 'Frozen environment manifest changed'}}},
                     {'run': '/r/2', 'repo': 'o/b', 'issue': '2', 'outcome': 'delivered',
                      'repairs': [{'diagnosis': 'edited pyproject.toml'}]}])

    def ledger(self, rows):
        (self.root / 'ledger.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))

    def args(self, **kw):
        return argparse.Namespace(**{'config': str(self.root / 'cfg.json'), 'ledger': str(self.root / 'ledger.jsonl'),
                                     'proposals': str(self.root / 'proposals.jsonl'), 'repo': 'gradrix/gflo',
                                     'api': 'https://forge/api/v1', 'token_file': '', 'dry_run': False, **kw})

    def test_a_recurring_problem_becomes_one_change_request_with_its_evidence(self):
        model, forge = Model([GOOD]), Forge()
        result = improve.run(self.args(), client=model, forge=forge)
        self.assertEqual(result, {'proposed': 'frozen-manifest-edits', 'issue': 'https://forge/gflo/issues/9'})
        self.assertEqual([r['run'] for r in model.payloads[0]['runs']], ['/r/1', '/r/2'])  # clean deliveries left out
        self.assertEqual(model.payloads[0]['runs'][0]['failure_attribution']['learning_target'], 'coder')
        self.assertEqual(model.payloads[0]['successful_experiences'], [])  # model claims alone are not successes
        self.assertIn('ops/factory/improve.py', model.payloads[0]['files'])  # listed without git (a snapshot on the rig)
        path, data = forge.posted[0]
        self.assertEqual((path, data['labels']), ('repos/gradrix/gflo/issues', [1, 2, 4]))
        self.assertIn('### What do you need?\n\nSomething changed or built', data['body'])  # built by the issue loop
        self.assertIn('`/r/1` (o/a#1, stopped)', data['body'])
        self.assertEqual(json.loads((self.root / 'proposals.jsonl').read_text())['key'], 'frozen-manifest-edits')

    def test_a_problem_is_never_proposed_twice_and_needs_two_runs(self):
        improve.run(self.args(), client=Model([GOOD]), forge=Forge())
        weak = dict(GOOD, key='other', runs=['/r/1'])
        model = Model([GOOD, weak])
        with self.assertRaisesRegex(improve.engine.EngineError, 'at least two'):
            improve.run(self.args(), client=model, forge=Forge())
        self.assertIn('frozen-manifest-edits', model.payloads[0]['already_proposed'])

    def test_bounded_nothing_recurs_too_many_open_no_problem_or_dry_run_files_nothing(self):
        forge = Forge()
        self.ledger([{'run': '/r/1', 'outcome': 'stopped'}])
        self.assertIsNone(improve.run(self.args(), client=Model([]), forge=forge)['proposed'])
        self.setUp()
        busy = Forge([{'title': 'a'}, {'title': 'b'}])
        self.assertIsNone(improve.run(self.args(), client=Model([]), forge=busy)['proposed'])
        self.assertIsNone(improve.run(self.args(), client=Model([{'problem': None}]), forge=forge)['proposed'])
        self.assertTrue(improve.run(self.args(dry_run=True), client=Model([GOOD]), forge=forge)['dry_run'])
        self.assertEqual((forge.posted, busy.posted), ([], []))
        self.assertFalse((self.root / 'proposals.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
