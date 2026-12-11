import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'factory'))
import answer  # noqa: E402


class FakeClient:
    """Replays tool calls; records the tool names each request offered."""

    def __init__(self, calls):
        self.calls = list(calls)
        self.offered = []
        self.messages = []

    def request(self, path, body, timeout=None):
        self.offered.append(sorted(t['function']['name'] for t in body['tools']))
        self.messages.append([dict(m) for m in body['messages']])
        name, args = self.calls.pop(0)
        return {'choices': [{'message': {'content': '', 'tool_calls': [
            {'id': str(len(self.calls)), 'function': {'name': name, 'arguments': json.dumps(args)}}]}}]}


def run(argv, client):
    out = io.StringIO()
    with mock.patch.object(answer, 'ModelWorker', lambda config, sandbox: client), \
            mock.patch.object(sys, 'argv', ['answer.py', *argv]), redirect_stdout(out):
        answer.main()
    return json.loads(out.getvalue())


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / 'lab').mkdir()
        (self.tmp / 'lab' / 'hosts.yml').write_text('node-1:\n  ram: 32G\n')
        (self.tmp / 'issue.json').write_text(json.dumps({'repo': 'home-lab', 'number': 7, 'title': 'How much RAM?',
            'body': 'On node-1.', 'comments': [{'user': 'gradrix', 'body': 'And in GB?'}]}))
        (self.tmp / 'config.json').write_text(json.dumps({'model': 'qwen4-35b', 'reasoning': 'medium', 'endpoint': 'http://x'}))
        self.base = [str(self.tmp / 'issue.json'), '--config', str(self.tmp / 'config.json')]

    def test_lab_mode_reads_snapshots_and_never_offers_web_tools(self):
        client = FakeClient([('grep', {'snapshot': 'lab', 'pattern': 'ram'}), ('answer', {'answer': '32 GB (hosts.yml:2)'})])
        result = run(self.base + ['--snapshot', f'lab={self.tmp / "lab"}'], client)
        self.assertEqual(result['answer'], '32 GB (hosts.yml:2)')
        self.assertEqual(result['mode'], 'lab')
        self.assertEqual(client.offered[0], ['answer', 'grep', 'list', 'read'])
        tool_reply = client.messages[1][-1]['content']
        self.assertIn('hosts.yml:2', tool_reply)
        question = client.messages[0][1]['content']
        self.assertIn('How much RAM?', question)
        self.assertIn('And in GB?', question)

    def test_web_mode_offers_only_web_tools(self):
        client = FakeClient([('grep', {'snapshot': 'lab', 'pattern': 'ram'}), ('answer', {'answer': 'see docs'})])
        result = run(self.base + ['--web'], client)
        self.assertEqual(client.offered[0], ['answer', 'fetch', 'search'])
        self.assertIn('error', client.messages[1][-1]['content'])  # a lab tool call is refused
        self.assertEqual(result['mode'], 'web')

    def test_lab_mode_needs_a_snapshot(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr', io.StringIO()):
            run(self.base, FakeClient([]))


if __name__ == '__main__':
    unittest.main()
