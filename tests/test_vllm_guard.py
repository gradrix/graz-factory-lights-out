"""ops/gpu/vllm_guard.py and ops/gpu/media_hook.py: an image job and vLLM take turns on the one GPU."""
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'gpu'))

import lease  # noqa: E402
import media_hook  # noqa: E402
import vllm_guard  # noqa: E402


class FakeDocker:
    def __init__(self, running=True):
        self.is_running, self.calls = running, []

    def running(self):
        return self.is_running

    def stop(self):
        self.calls.append('stop')
        self.is_running = False

    def start(self):
        self.calls.append('start')
        self.is_running = True


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.clock = Clock()
        self.gpu = lease.Gpu(root / 'lease', clock=self.clock, boot='b', starts=lambda pid: 1,
                             alive=lambda pid, start=None: True)
        self.docker, self.answer = FakeDocker(), [True]
        self.marker = root / 'state' / 'guard-stopped'
        self.lines = []
        self.guard = vllm_guard.Guard(self.gpu, self.docker, lambda: self.answer[0], self.marker, start_s=60,
                                      clock=self.clock, sleep=self.clock.sleep, say=self.lines.append)

    def hold(self, name, kind, cls='interactive'):
        lid = self.gpu.request(name, cls=cls, kind=kind, pid=4242)
        self.assertTrue(self.gpu.try_grant(lid))
        return lid

    def test_an_llm_holder_leaves_vllm_alone(self):
        self.hold('skills:a', 'llm', cls='batch')
        self.guard.step()
        self.assertEqual(self.docker.calls, [])
        self.assertFalse(self.marker.exists())

    def test_an_image_job_stops_vllm_and_its_end_starts_it_under_our_own_turn(self):
        image = self.hold('image', 'media')
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop'])
        self.assertTrue(self.marker.exists())
        lab = self.gpu.request('skills:a', cls='batch', kind='llm', pid=4343)  # a lab call waits meanwhile
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop'], 'no start while the image job holds the GPU')
        self.gpu.release(image)
        started = []
        self.guard.ready = lambda: started.append(self.gpu.status()['holder']['name']) or True
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop', 'start'])
        self.assertEqual(started, ['vllm-guard: start vLLM'], 'vLLM starts while the guard holds the GPU')
        self.assertFalse(self.marker.exists())
        self.assertIsNone(self.gpu.status()['holder'], 'the guard gives the GPU back once vLLM answers')
        self.assertTrue(self.gpu.try_grant(lab))

    def test_our_turn_comes_before_a_factory_call_that_waited_too(self):
        image = self.hold('image', 'media')
        self.guard.step()
        factory = self.gpu.request('factory', cls='factory', kind='llm', pid=4343)
        self.gpu.release(image)
        self.assertFalse(self.gpu.try_grant(factory), 'the guard (interactive, older) is first')

    def test_vllm_stops_only_once_its_running_requests_end(self):
        busy = [2]
        self.guard.busy = lambda: busy[0]
        self.hold('image', 'media')
        self.guard.step()
        self.assertEqual(self.docker.calls, [], 'a request still generates')
        busy[0] = 0
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop'])

    def test_a_request_that_never_ends_holds_the_image_job_at_most_drain_max(self):
        self.guard.busy = lambda: 1
        self.hold('image', 'media')
        self.guard.step()
        self.clock.now += vllm_guard.DRAIN_MAX_S
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop'])

    def test_a_vllm_stopped_by_hand_stays_stopped(self):
        self.docker.is_running = False
        self.guard.step()
        self.assertEqual(self.docker.calls, [])
        self.assertEqual(self.gpu.status()['waiting'], [])

    def test_a_marker_left_by_a_reboot_brings_vllm_back(self):
        self.docker.is_running = False
        self.marker.parent.mkdir(parents=True)
        self.marker.touch()
        self.guard.step()
        self.assertEqual(self.docker.calls, ['start'])
        self.assertFalse(self.marker.exists())

    def test_a_start_that_never_answers_gives_the_gpu_back_and_retries_later(self):
        image = self.hold('image', 'media')
        self.guard.step()
        self.gpu.release(image)
        self.answer[0] = False
        self.guard.step()
        self.assertIsNone(self.gpu.status()['holder'])
        self.assertTrue(self.marker.exists())
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop', 'start'], 'waits before the next try')
        self.clock.now += vllm_guard.RETRY_S
        self.answer[0] = True
        self.docker.is_running = False
        self.guard.step()
        self.assertEqual(self.docker.calls, ['stop', 'start', 'start'])
        self.assertFalse(self.marker.exists())


class Server:
    def __init__(self, status=200):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(status)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class MediaHookTests(unittest.TestCase):
    def test_only_media_waits(self):
        self.assertEqual(media_hook.main(['llm']), 0)

    def test_a_stopped_server_is_free(self):
        self.assertTrue(media_hook.wait_free(f'http://127.0.0.1:{free_port()}', 0))

    def test_a_running_server_even_refusing_the_key_is_not_free(self):
        for status in (200, 401):
            server = Server(status)
            self.addCleanup(server.close)
            clock = Clock()
            self.assertFalse(media_hook.wait_free(server.url, 10, sleep=clock.sleep, clock=clock))

    def test_free_once_the_guard_stopped_it(self):
        server = Server()
        clock = Clock()
        polls = []

        def sleep(s):
            polls.append(s)
            if len(polls) == 2:
                server.close()
            clock.sleep(s)
        self.assertTrue(media_hook.wait_free(server.url, 60, sleep=sleep, clock=clock))
        self.assertEqual(len(polls), 2)


if __name__ == '__main__':
    unittest.main()
