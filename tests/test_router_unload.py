"""GPU lease hook ops/gpu/router_unload.py: a media lease starts only on a free GPU."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'gpu'))

import router_unload  # noqa: E402


class FakeRouter:
    """A llama.cpp router: /v1/models with states, /models/unload that takes `settle` polls to take effect."""

    def __init__(self, states, key='k', settle=0, unload_status=200):
        self.states, self.key, self.settle, self.unload_status = dict(states), key, settle, unload_status
        self.unloads, self.pending, self.polls = [], {}, 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get('Authorization') != f'Bearer {outer.key}':
                    return self.reply(401, {'error': 'Invalid API Key'})
                outer.polls += 1
                for name in list(outer.pending):
                    outer.pending[name] -= 1
                    if outer.pending[name] <= 0:
                        outer.states[name] = 'unloaded'
                        del outer.pending[name]
                self.reply(200, {'data': [{'id': n, 'status': {'value': v}} for n, v in outer.states.items()]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.unloads.append(body['model'])
                if outer.unload_status != 200:
                    return self.reply(outer.unload_status, {'error': 'boom'})
                outer.pending[body['model']] = outer.settle
                if outer.settle == 0:
                    outer.states[body['model']] = 'unloaded'
                self.reply(200, {'success': True})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name) / 'api-key'
        self.key.write_text('k\n')
        self.saved = dict(os.environ)
        os.environ['GFLO_ROUTER_KEY_FILE'] = str(self.key)
        os.environ['GFLO_ROUTER_WAIT_S'] = '3'
        self.routers = []

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        for router in self.routers:
            router.close()
        self.tmp.cleanup()

    def router(self, *args, **kwargs):
        router = FakeRouter(*args, **kwargs)
        self.routers.append(router)
        os.environ['GFLO_ROUTER_URL'] = router.url
        return router

    def test_media_unloads_the_loaded_model_and_waits_until_it_is_gone(self):
        router = self.router({'a': 'loaded', 'b': 'unloaded'}, settle=2)
        self.assertEqual(router_unload.main(['media']), 0)
        self.assertEqual(router.unloads[:1], ['a'])
        self.assertNotIn('b', router.unloads)
        self.assertEqual(set(router.states.values()), {'unloaded'})

    def test_llm_lease_leaves_the_router_alone(self):
        router = self.router({'a': 'loaded'})
        self.assertEqual(router_unload.main(['llm']), 0)
        self.assertEqual(router_unload.main([]), 0)
        self.assertEqual((router.unloads, router.polls), ([], 0))

    def test_a_model_that_never_unloads_fails_the_hook(self):
        router = self.router({'a': 'loaded'}, settle=10 ** 6)
        os.environ['GFLO_ROUTER_WAIT_S'] = '0'
        self.assertEqual(router_unload.main(['media']), 1)
        self.assertEqual(router.unloads, ['a'])

    def test_a_loading_model_counts_as_holding_vram(self):
        router = self.router({'a': 'loading'})
        self.assertEqual(router_unload.main(['media']), 0)
        self.assertEqual(router.unloads, ['a'])

    def test_router_errors_and_a_wrong_key_fail_the_hook(self):
        self.router({'a': 'loaded'}, unload_status=500)
        self.assertEqual(router_unload.main(['media']), 1)
        self.router({'a': 'loaded'}, key='other')
        self.assertEqual(router_unload.main(['media']), 1)

    def test_missing_key_file_fails_because_free_vram_cannot_be_known(self):
        self.router({'a': 'loaded'})
        self.key.unlink()
        self.assertEqual(router_unload.main(['media']), 1)

    def test_no_router_running_means_no_vram_held(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            os.environ['GFLO_ROUTER_URL'] = f'http://127.0.0.1:{sock.getsockname()[1]}'
        self.assertEqual(router_unload.main(['media']), 0)

    def test_hook_runs_through_the_real_lease_cli(self):
        """The lease appends the kind to GPU_LEASE_HOOK: a media grant unloads, an llm grant does not."""
        import subprocess
        router = self.router({'a': 'loaded'})
        env = dict(os.environ, GPU_LEASE_DIR=str(Path(self.tmp.name) / 'lease'), GPU_LEASE_POLL='0.1',
                   GPU_LEASE_HOOK=f'{sys.executable} {ROOT / "ops/gpu/router_unload.py"}')
        lease = [sys.executable, str(ROOT / 'ops/gpu/lease.py')]
        subprocess.run([*lease, 'run', '--name', 'x', '--class', 'batch', '--', 'true'], env=env, check=True)
        self.assertEqual(router.unloads, [])
        subprocess.run([*lease, 'run', '--name', 'img', '--class', 'interactive', '--kind', 'media', '--', 'true'],
                       env=env, check=True)
        self.assertEqual(router.unloads, ['a'])


if __name__ == '__main__':
    unittest.main()
