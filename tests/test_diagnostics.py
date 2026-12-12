"""Trusted probes use owner policy; generated code cannot choose a network target."""
import contextlib
import http.server
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from gflo.diagnostics import PolicyError, Registry, _http_probe

COMMIT = 'a' * 40


class Handler(http.server.BaseHTTPRequestHandler):
    visits = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).visits.append(self.path)
        status, body = 200, b'operation works'
        if self.path == '/fail':
            status, body = 500, b'private response secret=not-for-model'
        elif self.path == '/auth':
            status, body = 403, b'private response secret=not-for-model'
        elif self.path == '/redirect':
            status, body = 302, b''
        elif self.path == '/large':
            body = b'x' * 65537
        elif self.path == '/slow':
            time.sleep(.2)
        self.send_response(status)
        if status == 302:
            self.send_header('Location', '/sink')
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)


class DiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.policy = self.root / 'policy.json'
        self.payload = {'version': 1, 'targets': {
            name: {'url': f'http://127.0.0.1:{self.server.server_port}/{path}',
                   'status': 200, 'contains': 'operation works', 'phase': 'staging', 'commit': COMMIT}
            for name, path in [('healthy', 'health'), ('failure', 'fail'), ('auth', 'auth'),
                               ('redirect', 'redirect'), ('large', 'large'), ('slow', 'slow')]}}
        self.write_policy()
        Handler.visits = []

    def write_policy(self):
        self.policy.write_text(json.dumps(self.payload))
        self.policy.chmod(0o600)

    def test_real_operation_and_provenance(self):
        registry = Registry.from_file(self.policy)
        self.assertNotIn('url', json.dumps(registry.targets))
        good = registry.probe('healthy')
        self.assertTrue(good['passed'])
        self.assertEqual(good['declared_commit'], COMMIT)
        self.assertEqual(good['source'], 'owner-policy')
        self.assertEqual(good['observed_status'], 200)
        self.assertTrue(good['body_match'])
        self.assertNotIn('accepted', good)
        self.assertNotIn('url', json.dumps(good))
        bad = registry.probe('failure')
        self.assertFalse(bad['passed'])
        self.assertEqual(bad['error_category'], 'status')
        self.assertNotIn('private', json.dumps(bad))
        self.assertNotIn('not-for-model', json.dumps(bad))

    def test_auth_redirect_body_limit_and_timeout(self):
        registry = Registry.from_file(self.policy)
        for target, category in [('auth', 'auth'), ('redirect', 'status'), ('large', 'body'), ('slow', 'timeout')]:
            with self.subTest(target=target):
                result = registry.probe(target, timeout=.1 if target == 'slow' else 1)
                self.assertFalse(result['passed'])
                self.assertEqual(result['error_category'], category)
        self.assertNotIn('/sink', Handler.visits)

    def test_body_mismatch_despite_healthy_status(self):
        self.payload['targets']['healthy']['contains'] = 'another operation'
        self.write_policy()
        result = Registry.from_file(self.policy).probe('healthy')
        self.assertEqual(result['observed_status'], 200)
        self.assertFalse(result['body_match'])
        self.assertFalse(result['passed'])
        self.assertEqual(result['error_category'], 'body')

    def test_no_environment_proxy(self):
        with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:1', 'HTTP_PROXY': 'http://127.0.0.1:1',
                                     'no_proxy': '', 'NO_PROXY': ''}):
            self.assertTrue(Registry.from_file(self.policy).probe('healthy')['passed'])

    def test_unknown_and_malicious_ids_never_network(self):
        registry = Registry.from_file(self.policy)
        with patch('gflo.diagnostics._observe', side_effect=AssertionError('network')):
            for target in ['unknown', 'http://127.0.0.1/', '../healthy', 'healthy\nAuthorization: secret', None]:
                with self.subTest(target=target), self.assertRaises(PolicyError):
                    registry.probe(target)

    def test_policy_permissions_owner_symlink_and_location(self):
        with self.assertRaises(PolicyError):
            Registry.from_file(Path('relative.json'))
        self.policy.chmod(0o644)
        with self.assertRaises(PolicyError):
            Registry.from_file(self.policy)
        self.policy.chmod(0o600)
        with patch('gflo.diagnostics.os.getuid', return_value=os.getuid() + 1), self.assertRaises(PolicyError):
            Registry.from_file(self.policy)
        link = self.root / 'link'
        link.symlink_to(self.policy)
        with self.assertRaises(PolicyError):
            Registry.from_file(link)
        parent = self.root / 'parent'
        parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(PolicyError):
            Registry.from_file(parent / 'policy.json')
        with self.assertRaises(PolicyError):
            Registry.from_file(self.policy, candidate_root=self.root)

    def test_policy_tamper_fails_before_network(self):
        registry = Registry.from_file(self.policy)
        self.payload['targets']['healthy']['url'] = 'http://127.0.0.1:1/'
        self.write_policy()
        with patch('gflo.diagnostics._observe', side_effect=AssertionError('network')):
            with self.assertRaises(PolicyError):
                registry.probe('healthy')

    def test_policy_rejects_credentials_and_unbounded_fields(self):
        for field, value in [('url', 'http://user:secret@example.com/'), ('url', 'http://example.com/?token=secret'),
                             ('url', 'file:///etc/passwd'), ('url', 'http://example.com/#fragment'),
                             ('status', 403), ('contains', ''), ('commit', 'HEAD')]:
            with self.subTest(field=field, value=value):
                self.payload['targets']['healthy'][field] = value
                self.write_policy()
                with self.assertRaises(PolicyError):
                    Registry.from_file(self.policy)
                self.setUp_payload_field(field)

    def setUp_payload_field(self, field):
        defaults = {'url': f'http://127.0.0.1:{self.server.server_port}/health',
                    'status': 200, 'contains': 'operation works', 'commit': COMMIT}
        self.payload['targets']['healthy'][field] = defaults[field]

    def test_error_categories_never_expose_raw_exception(self):
        import ssl
        import urllib.error
        errors = [(socket.gaierror('private-secret'), 'DNS'), (ssl.SSLError('private-secret'), 'TLS'),
                  (ConnectionRefusedError('private-secret'), 'connect'), (TimeoutError('private-secret'), 'timeout'),
                  (OSError('private-secret'), 'unavailable')]
        for error, category in errors:
            registry = Registry.from_file(self.policy)
            with self.subTest(category=category), patch('urllib.request.OpenerDirector.open',
                    side_effect=urllib.error.URLError(error)):
                result = _http_probe(self.payload['targets']['healthy'], 1)
                self.assertEqual(result['error_category'], category)
                self.assertNotIn('private-secret', json.dumps(result))

    def test_cache_is_per_candidate_and_persistent(self):
        cache = self.root / 'cache'
        registry = Registry.from_file(self.policy, cache_dir=cache)
        first = registry.probe('healthy', candidate_commit='b' * 40)
        self.assertEqual(len(Handler.visits), 1)
        self.assertEqual(registry.probe('healthy', candidate_commit='b' * 40), first)
        self.assertEqual(Registry.from_file(self.policy, cache_dir=cache).probe('healthy', candidate_commit='b' * 40), first)
        self.assertEqual(len(Handler.visits), 1)
        registry.probe('healthy', candidate_commit='c' * 40)
        self.assertEqual(len(Handler.visits), 2)
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
        for path in cache.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('http:', path.read_text())

    def test_timeout_validation_and_cap(self):
        registry = Registry.from_file(self.policy)
        for timeout in [0, -1, float('inf'), float('nan'), True]:
            with self.subTest(timeout=timeout), self.assertRaises(PolicyError):
                registry.probe('healthy', timeout=timeout)
        with patch('gflo.diagnostics._observe', return_value={'observed_status': 200, 'body_match': True,
                'passed': True, 'error_category': None}) as observed:
            registry.probe('healthy', timeout=500)
            self.assertEqual(observed.call_args.args[1], 10)

    def test_cached_success_does_not_hide_policy_change(self):
        registry = Registry.from_file(self.policy)
        self.assertTrue(registry.probe('healthy')['passed'])
        self.policy.chmod(0o644)
        with patch('gflo.diagnostics._observe', side_effect=AssertionError('network')), self.assertRaises(PolicyError):
            registry.probe('healthy')

    def test_private_cache_is_outside_candidate_and_invalid_receipt_is_refused(self):
        with self.assertRaises(PolicyError):
            Registry.from_file(self.policy, cache_dir=self.root / 'candidate/cache', candidate_root=self.root / 'candidate')
        cache = self.root / 'cache'
        Registry.from_file(self.policy, cache_dir=cache).probe('healthy')
        receipt = next(cache.iterdir())
        data = json.loads(receipt.read_text())
        data['observed_status'] = 403
        receipt.write_text(json.dumps(data))
        with patch('gflo.diagnostics._observe', side_effect=AssertionError('network')), self.assertRaises(PolicyError):
            Registry.from_file(self.policy, cache_dir=cache).probe('healthy')

    def test_policy_duplicate_keys_and_nonregular_file_refused(self):
        self.policy.write_text('{"version":1,"version":1,"targets":{}}')
        with self.assertRaises(PolicyError):
            Registry.from_file(self.policy)
        self.policy.unlink()
        os.mkfifo(self.policy, 0o600)
        with self.assertRaises(PolicyError):
            Registry.from_file(self.policy)
