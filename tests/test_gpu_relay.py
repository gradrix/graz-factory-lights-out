"""Model relay for agents without safe points (unit 31): every forwarded call takes a GPU safe point first and steps
aside after, callers need the relay's key, streams pass through unchanged and every call's tokens are recorded."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'gpu'))
sys.path.insert(0, str(ROOT))

import relay  # noqa: E402
from gflo import gpu_turn  # noqa: E402

SSE = (b'data: {"choices":[{"delta":{"content":"he"}}]}\n\n'
       b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n'
       b'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":7,'
       b'"prompt_tokens_details":{"cached_tokens":100}}}\n\n'
       b'data: [DONE]\n\n')


class Upstream(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        Upstream.seen.append({'auth': self.headers.get('Authorization'), 'body': body})
        time.sleep(body.get('delay', 0))
        self.send_response(200)
        if body.get('stream'):
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(SSE)
        else:
            out = json.dumps({'choices': [{'message': {'content': 'ok'}}],
                              'usage': {'prompt_tokens': 50, 'completion_tokens': 3}}).encode()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)


class RelayTest(unittest.TestCase):
    def setUp(self):
        Upstream.seen = []
        self.tmp = Path(tempfile.mkdtemp())
        self.up = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.calls = []  # the order of GPU steps and forwarded requests
        self.log = self.tmp / 'calls.jsonl'
        r = relay.Relay(f'http://127.0.0.1:{self.up.server_port}', 'ROUTER', 'CLIENT', self.log)
        self.server = relay.serve('127.0.0.1:0', r)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/v1/chat/completions'
        steps = [mock.patch.object(gpu_turn, 'safe_point', side_effect=lambda *, strict: self.calls.append('safe') or 0.0),
                 mock.patch.object(gpu_turn, 'step_aside', side_effect=lambda: self.calls.append('aside'))]
        for step in steps:
            step.start()
            self.addCleanup(step.stop)

    def tearDown(self):
        self.server.shutdown()
        self.up.shutdown()

    def post(self, body, key='CLIENT'):
        request = urllib.request.Request(self.url, data=json.dumps(body).encode(), method='POST',
                                         headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_checkpoint_error_denies_before_and_after_stream_headers_then_recovers(self):
        def delayed_failure(*, strict):
            time.sleep(.1)
            raise OSError('private detail')

        with mock.patch.object(gpu_turn, 'safe_point', side_effect=OSError('private detail')):
            with self.assertRaises(urllib.error.HTTPError) as denied:
                self.post({})
            self.assertEqual(denied.exception.code, 503)
            self.assertNotIn(b'private detail', denied.exception.read())
        with mock.patch.object(gpu_turn, 'safe_point', side_effect=delayed_failure), \
                mock.patch.object(relay, 'HOLD_AFTER_S', 0):
            event = self.post({'stream': True})
            self.assertEqual(json.loads(event.removeprefix(b'data: '))['error']['code'], 503)
        self.assertEqual((Upstream.seen, self.calls), ([], []))
        self.assertEqual([r['status'] for r in self.records() if 'status' in r], [503, 503])
        self.post({})
        self.assertEqual(self.calls, ['safe', 'aside'])
        self.assertEqual(len(Upstream.seen), 1)

    def test_a_call_takes_a_safe_point_before_and_steps_aside_after_and_records_its_tokens(self):
        out = json.loads(self.post({'model': 'qwen4-35b', 'messages': []}))
        self.assertEqual(out['choices'][0]['message']['content'], 'ok')
        self.assertEqual(self.calls, ['safe', 'aside'])
        self.assertEqual(Upstream.seen[0]['auth'], 'Bearer ROUTER')  # the router key never reaches the caller
        rec = self.records()[0]
        self.assertEqual((rec['model'], rec['status'], rec['prompt_tokens'], rec['completion_tokens']),
                         ('qwen4-35b', 200, 50, 3))

    def test_a_stream_passes_through_unchanged_with_usage_asked_for_and_recorded(self):
        out = self.post({'model': 'm', 'messages': [], 'stream': True})
        self.assertEqual(out, SSE)
        self.assertEqual(Upstream.seen[0]['body']['stream_options'], {'include_usage': True})
        rec = self.records()[0]
        self.assertEqual((rec['stream'], rec['prompt_tokens'], rec['completion_tokens'], rec['cached_tokens']),
                         (True, 120, 7, 100))

    def test_a_callers_own_stream_options_are_kept(self):
        self.post({'model': 'm', 'messages': [], 'stream': True, 'stream_options': {'include_usage': False}})
        self.assertEqual(Upstream.seen[0]['body']['stream_options'], {'include_usage': False})

    def test_a_caller_without_the_relay_key_is_refused_and_takes_no_gpu_turn(self):
        for key in ('ROUTER', 'wrong'):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                self.post({'model': 'm', 'messages': []}, key=key)
            self.assertEqual(refused.exception.code, 401)
        self.assertEqual((Upstream.seen, self.calls), ([], []))

    def test_an_unreachable_router_still_steps_aside_and_is_recorded(self):
        self.up.shutdown()
        self.up.server_close()
        with self.assertRaises(urllib.error.HTTPError) as failed:
            self.post({'model': 'm', 'messages': []})
        self.assertEqual(failed.exception.code, 502)
        for _ in range(250):  # the client sees the status line before the relay finishes the call
            if self.log.exists() and self.log.read_text().strip():
                break
            time.sleep(0.02)
        self.assertEqual(self.calls, ['safe', 'aside'])
        self.assertEqual(self.records()[0]['status'], 502)


class ParallelCalls(RelayTest):
    def test_the_gpu_is_marked_idle_only_when_the_last_parallel_call_ends(self):
        slow = threading.Thread(target=self.post, args=({'model': 'm', 'messages': [], 'delay': 0.8},))
        slow.start()
        time.sleep(0.2)
        self.post({'model': 'm', 'messages': []})  # ends while the slow call still runs
        self.assertNotIn('aside', self.calls)
        slow.join()
        self.assertEqual(self.calls.count('aside'), 1)
        self.assertEqual(self.calls[-1], 'aside')


class KvRoom(RelayTest):
    def test_a_call_waits_for_room_in_the_kv_pool_and_goes_when_a_call_ends(self):
        with mock.patch.object(relay, 'KV_BUDGET', 40000), mock.patch.object(relay, 'GEN_RESERVE', 10000):
            big = 'x' * 45000  # ~15000 tokens + 10000 reply: 25000 each, two do not fit in 40000
            first = threading.Thread(target=self.post, args=({'model': 'm', 'messages': [big], 'delay': 0.8},))
            first.start()
            time.sleep(0.2)
            began = time.monotonic()
            self.post({'model': 'm', 'messages': [big]})
            self.assertGreater(time.monotonic() - began, 0.4)  # it waited for the first call to end
            first.join()
        entries = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual(sorted(e['kv_wait_s'] > 0.3 for e in entries), [False, True])

    def test_a_call_gives_the_gpu_away_only_after_the_calls_in_flight_end(self):
        safe_at, slow_done = [], []
        due = mock.patch.object(relay.Relay, 'due', lambda r: True)
        timed = mock.patch.object(gpu_turn, 'safe_point', side_effect=lambda *, strict: safe_at.append(time.monotonic()) or 0.0)
        for p in (due, timed):
            p.start()
            self.addCleanup(p.stop)

        def slow():
            self.post({'model': 'm', 'messages': [], 'delay': 0.8})
            slow_done.append(time.monotonic())
        first = threading.Thread(target=slow)
        first.start()
        time.sleep(0.3)  # the slow call is on the GPU now
        self.post({'model': 'm', 'messages': []})
        first.join()
        self.assertEqual(len(safe_at), 2)
        self.assertGreaterEqual(safe_at[1], slow_done[0] - 0.05, 'the second safe point waited for the first call')

    def test_calls_run_side_by_side_while_nobody_waits(self):
        safe_at, slow_done = [], []
        timed = mock.patch.object(gpu_turn, 'safe_point', side_effect=lambda *, strict: safe_at.append(time.monotonic()) or 0.0)
        timed.start()
        self.addCleanup(timed.stop)
        first = threading.Thread(target=lambda: (self.post({'model': 'm', 'messages': [], 'delay': 0.8}),
                                                 slow_done.append(time.monotonic())))
        first.start()
        time.sleep(0.3)
        self.post({'model': 'm', 'messages': []})
        second_done = time.monotonic()
        first.join()
        self.assertEqual(len(safe_at),1)
        self.assertLess(second_done,slow_done[0])

    def test_the_room_check_is_off_by_default(self):
        self.assertEqual(relay.KV_BUDGET, 0)
        self.assertEqual(relay.Relay('http://127.0.0.1:1', 'ROUTER', 'CLIENT', self.log).admit(10 ** 9), 0.0)

    def test_a_call_alone_always_goes_however_large(self):
        with mock.patch.object(relay, 'KV_BUDGET', 1000):
            self.post({'model': 'm', 'messages': ['x' * 30000]})
        self.assertEqual(json.loads(self.log.read_text().splitlines()[0])['kv_wait_s'], 0.0)


class UsageOf(unittest.TestCase):
    def test_no_usage_gives_empty_counts(self):
        self.assertEqual(relay.usage_of(b'not json', False), {'prompt_tokens': None, 'completion_tokens': None})
        self.assertEqual(relay.usage_of(b'data: [DONE]\n', True), {'prompt_tokens': None, 'completion_tokens': None})


if __name__ == '__main__':
    unittest.main()


class Orphan(unittest.TestCase):
    """2026-12-14: a relay outlived its killed cell, kept the port and asked for the GPU on its own; the next cell's
    relay could not bind and its agent talked to the orphan."""

    def test_the_relay_stops_when_its_parent_is_gone(self):
        parents = iter([500, 500, 1])
        stopped = threading.Event()
        watcher = threading.Thread(target=relay.watch_parent, args=(stopped.set, 500),
                                   kwargs={'interval': 0.01, 'getppid': lambda: next(parents)})
        watcher.start()
        watcher.join(2)
        self.assertTrue(stopped.is_set())

    def test_the_relay_keeps_serving_while_its_parent_lives(self):
        stopped = threading.Event()
        done = threading.Event()
        calls = []

        def getppid():
            calls.append(1)
            if len(calls) >= 5:
                done.set()
                raise SystemExit  # ends the watcher thread after five checks
            return 500
        watcher = threading.Thread(target=lambda: self._run(stopped, getppid))
        watcher.start()
        done.wait(2)
        watcher.join(2)
        self.assertFalse(stopped.is_set())

    @staticmethod
    def _run(stopped, getppid):
        try:
            relay.watch_parent(stopped.set, 500, interval=0.01, getppid=getppid)
        except SystemExit:
            pass


class HeldWhileWaiting(unittest.TestCase):
    """A streamed call that waits for the GPU gets its headers and keep-alives at once, so the client's request timer
    (Pi: 5 minutes to the headers) does not end the run while factory or photo work has the GPU."""

    tearDown, post, records = RelayTest.tearDown, RelayTest.post, RelayTest.records

    def setUp(self):
        RelayTest.setUp(self)
        for name, value in (('HOLD_AFTER_S', 0.2), ('KEEPALIVE_S', 0.1)):
            p = mock.patch.object(relay, name, value)
            p.start()
            self.addCleanup(p.stop)
        slow = mock.patch.object(gpu_turn, 'safe_point', side_effect=lambda *, strict: time.sleep(0.7) or 0.7)
        slow.start()
        self.addCleanup(slow.stop)

    def test_a_long_wait_sends_headers_then_keepalives_then_the_stream(self):
        request = urllib.request.Request(self.url, data=json.dumps({'model': 'm', 'messages': [], 'stream': True}).encode(),
                                         method='POST', headers={'Authorization': 'Bearer CLIENT'})
        began = time.monotonic()
        with urllib.request.urlopen(request, timeout=0.45) as response:  # each read must arrive within 0.45 s
            headers_after = time.monotonic() - began
            self.assertEqual(response.headers['Content-Type'], 'text/event-stream')
            out = response.read()
        self.assertLess(headers_after, 0.45)
        self.assertTrue(out.startswith(b': waiting for the GPU\n\n'))
        self.assertTrue(out.endswith(SSE))
        for _ in range(100):
            if len(self.log.read_text().splitlines()) >= 2:
                break
            time.sleep(0.02)
        opened, done = self.records()
        self.assertTrue(opened['wait_open'])
        self.assertEqual((done['id'], done['status'], done['gpu_wait_s']), (opened['id'], 200, 0.7))

    def test_a_plain_call_is_not_held(self):
        out = json.loads(self.post({'model': 'm', 'messages': []}))
        self.assertEqual(out['choices'][0]['message']['content'], 'ok')
        self.assertNotIn('wait_open', self.log.read_text())


class StartsAside(unittest.TestCase):
    def test_the_relay_gives_the_gpu_way_before_its_first_call(self):
        tmp = Path(tempfile.mkdtemp())
        for name in ('up', 'client'):
            (tmp / name).write_text('k')
        order = []
        server = mock.Mock()
        server.serve_forever.side_effect = lambda: order.append('serve')
        with mock.patch.object(gpu_turn, 'step_aside', side_effect=lambda: order.append('aside')), \
                mock.patch.object(relay, 'serve', return_value=server), \
                mock.patch.object(relay, 'watch_parent'):
            relay.main(['--listen', '127.0.0.1:0', '--upstream-key-file', str(tmp / 'up'),
                        '--client-key-file', str(tmp / 'client'), '--log', str(tmp / 'calls.jsonl')])
        self.assertEqual(order, ['aside', 'serve'])
