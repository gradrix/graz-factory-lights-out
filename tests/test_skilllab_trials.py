import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from ops.skilllab import trials


def job():
    return dict(models=['qwen4-35b'], arms={'none': '', 'v1': 'Use ABC'}, repeats=2,
                priority='batch', budget=1000, cases=[dict(name='one', kind='positive',
                prompt='what?', required=['abc'], forbidden=['bad'])])


class Trials(unittest.TestCase):
    def test_real_lease_local_router(self):
        requests = []

        class Router(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['content-length'])))
                requests.append((self.path, self.headers['Authorization'], payload))
                text = 'ABC' if payload['messages'][0]['role'] == 'system' else 'Bad'
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(choices=[dict(message=dict(content=text), finish_reason='stop')],
                    usage=dict(prompt_tokens=5, completion_tokens=2))).encode())

        with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), Router) as server:
            key = Path(tmp)/'.local/state/gflo-router/api-key'
            key.parent.mkdir(parents=True)
            key.write_text('test-only')
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.dict(os.environ, HOME=tmp, GPU_LEASE_BIN=str(Path('ops/gpu/lease.py').resolve()),
                                GPU_LEASE_DIR=tmp, SKILLS_ROUTER_PORT=str(server.server_port), GPU_LEASE_HOOK=''):
                    rows = []
                    result = trials.run(job(), rows.append)
            finally:
                server.shutdown()
        self.assertEqual(len(requests), 4, rows)
        self.assertTrue(all(path == '/v1/chat/completions' and auth == 'Bearer test-only'
                            and payload['max_tokens'] == 250 for path, auth, payload in requests))
        self.assertEqual(result['rows'], rows)
        self.assertEqual(rows[0]['violations'], ['bad'])
        self.assertEqual(rows[0]['missing'], ['abc'])
        self.assertEqual(result['summary'][1]['diff'], 1)
        self.assertEqual(result['summary'][1]['tokens_out'], 4)

    @patch.dict(os.environ, SKILLS_GATEWAY='https://gateway.invalid', SKILLS_GATEWAY_TOKEN='secret')
    @patch.object(trials, '_post')
    def test_claude_and_privacy(self, post):
        request = job()
        request['models'] = ['claude-test']
        post.return_value = dict(content=[dict(type='text', text='abc')], stop_reason='end_turn',
                                 usage=dict(input_tokens=50, output_tokens=7))
        result = trials.run(request, lambda row: None)
        self.assertEqual(result['summary'][0]['score'], 1)
        self.assertEqual(result['summary'][0]['tokens_out'], 14)
        self.assertNotIn('secret', json.dumps(result))
        self.assertEqual(post.call_args.args[1], '/v1/messages')
        self.assertEqual(post.call_args.args[2]['x-api-key'], 'secret')
        request['cases'][0]['prompt'] = 'personal@example.com'
        with self.assertRaises(ValueError):
            trials.run(request, lambda row: None)
        self.assertEqual(post.call_count, 4)

    @patch.object(trials, '_leased')
    def test_failed_calls_block_scores(self, call):
        call.return_value = ({'error': {'raw': 'secret'}}, 1)
        result = trials.run(job(), lambda row: None)
        self.assertEqual(result['summary'][0]['errors'], 2)
        self.assertIsNone(result['summary'][1]['diff'])
        self.assertNotIn('secret', json.dumps(result))


class Recovery(unittest.TestCase):
    @patch.object(trials, '_leased')
    def test_interrupted_job_preserves_result_and_retries_only_empty_queue_timeout(self, call):
        from ops.skilllab.studio import Studio
        request = dict(job(), status='running', restarts=2, repeats=1)
        call.return_value = (dict(usage=dict(prompt_tokens=5, completion_tokens=2),
                                  choices=[dict(message=dict(content='ABC'), finish_reason='stop')]), 1)
        request['rows'] = trials.run(request, lambda _: None)['rows']
        request['rows'][1].update(error='Model or scheduler rejected the request', wait_s=1800.647,
                                  output='', seconds=0, tokens_in=0, tokens_out=0, score=None)
        call.reset_mock()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'studio').mkdir()
            (root/'studio/index.json').write_text(json.dumps(dict(jobs=[request])))
            studio = Studio(root, models=[])
            self.assertTrue(studio.step(trials.run))
            result = studio.index['jobs'][0]
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(len(result['rows']), 2)
        self.assertEqual(result['rows'][0], request['rows'][0])
        self.assertEqual(result['rows'][1]['wait_s'], 1801.647)
        self.assertEqual(result['rows'][1]['prior_error'], request['rows'][1]['error'])
        self.assertEqual(result['rows'][1]['score'], 1)

    @patch.object(trials.subprocess, 'run')
    def test_lease_timeout_retries_once_but_other_failures_do_not(self, run):
        request = dict(job(), arms={'none': ''}, repeats=1)
        run.return_value.returncode = 75
        run.return_value.stderr = b'no lease: abc: not granted within 1800 s'
        updates = []
        result = trials.run(request, updates.append)
        self.assertEqual(run.call_count, 2)
        self.assertIn('timed out', result['rows'][0]['error'])
        self.assertEqual(result['summary'][0]['runs'], 1)
        trials.run(dict(request, rows=[updates[0]]), updates.append)
        self.assertEqual(run.call_count, 2)
        run.return_value.stderr = b'other failure'
        trials.run(request, updates.append)
        self.assertEqual(run.call_count, 3)
