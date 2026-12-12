import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from ops.apps.forgejo_gateway import GatewayConfig, gateway_server


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        calls = self.calls
        class Upstream(BaseHTTPRequestHandler):
            def do_GET(handler):
                calls.append(('GET', handler.path, handler.headers.get('Authorization'), None))
                if handler.path.endswith('/labels?limit=1000'):
                    response = [{'id': 1, 'name': 'factory'}, {'id': 2, 'name': 'app'}, {'id': 3, 'name': 'change'}, {'id': 4, 'name': 'question'}]
                elif handler.path.endswith('/repos/gradrix/missing'):
                    handler.send_response(404)
                    handler.end_headers()
                    return
                elif handler.path.endswith('/redirect'):
                    handler.send_response(302)
                    handler.send_header('Location', '/api/v1/escaped')
                    handler.end_headers()
                    return
                else:
                    response = {'name': 'repo', 'secret': 'REAL_READ REAL_ISSUE READ_CAP ISSUE_CAP'}
                data = json.dumps(response).encode()
                handler.send_response(200)
                handler.end_headers()
                handler.wfile.write(data)
            def do_POST(handler):
                body = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                calls.append(('POST', handler.path, handler.headers.get('Authorization'), body))
                handler.send_response(201)
                handler.end_headers()
                handler.wfile.write(b'{"number":7,"title":"REAL_ISSUE"}')
            def log_message(self, *args):
                pass
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.config = GatewayConfig(upstream_url=f'http://127.0.0.1:{self.upstream.server_port}/api/v1', read_token='REAL_READ', issue_token='REAL_ISSUE', read_capability='READ_CAP', issue_capability='ISSUE_CAP', owner='gradrix')
        self.server = gateway_server(self.config, ('127.0.0.1', 0))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def request(self, method, path, token='READ_CAP', body=None):
        raw = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=raw, method=method, headers={'Authorization': f'token {token}', 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_read_and_create_use_distinct_real_credentials_without_leakage(self):
        status, body = self.request('GET', '/api/v1/user/repos')
        self.assertEqual(200, status)
        self.assertEqual('token REAL_READ', self.calls[-1][2])
        for secret in ('REAL_READ', 'REAL_ISSUE', 'READ_CAP', 'ISSUE_CAP'):
            self.assertNotIn(secret.encode(), body)
        status, body = self.request('POST', '/api/v1/repos/gradrix/project/issues', 'ISSUE_CAP', {'title': 'Task', 'body': 'Do it', 'labels': [1, 2]})
        self.assertEqual(201, status)
        self.assertEqual('POST', self.calls[-1][0])
        self.assertEqual('token REAL_ISSUE', self.calls[-1][2])
        self.assertNotIn(b'REAL_ISSUE', body)
        self.assertNotIn('REAL_READ', repr(self.config))

    def test_forbidden_mutations_never_reach_upstream(self):
        for method in ('PUT', 'PATCH', 'DELETE'):
            self.assertEqual(405, self.request(method, '/api/v1/repos/gradrix/project/issues/1', 'ISSUE_CAP', {})[0])
        for path in ('/api/v1/repos/else/project/issues', '/api/v1/repos/gradrix/project/pulls', '/api/v1/repos/gradrix/project/../issues', '/api/v1/repos/gradrix/%70roject/issues'):
            self.assertEqual(403, self.request('POST', path, 'ISSUE_CAP', {'title': 'x', 'body': 'y', 'labels': [1, 2]})[0])
        self.assertEqual([], self.calls)

    def test_wrong_capability_and_payload_rejected(self):
        self.assertEqual(403, self.request('GET', '/api/v1/user', 'wrong')[0])
        self.assertEqual(403, self.request('GET', '/api/v1/user', 'ISSUE_CAP')[0])
        self.assertEqual(403, self.request('POST', '/api/v1/repos/gradrix/project/issues', 'READ_CAP', {})[0])
        for payload in ({'title': 'x', 'body': 'y', 'labels': [1]}, {'title': 'x', 'body': 'y', 'labels': [2, 3]}, {'title': 'x', 'body': 'y', 'labels': [1, 2], 'assignees': ['owner']}, {'title': ' ', 'body': 'y', 'labels': [1, 2]}, {'title': 'x', 'body': 'y' * 70000, 'labels': [1, 2]}):
            self.assertIn(self.request('POST', '/api/v1/repos/gradrix/project/issues', 'ISSUE_CAP', payload)[0], (400, 413))
        self.assertFalse(any(call[0] == 'POST' for call in self.calls))

    def test_missing_repository_and_redirect_fail_closed(self):
        self.assertEqual(404, self.request('POST', '/api/v1/repos/gradrix/missing/issues', 'ISSUE_CAP', {'title': 'x', 'body': 'y', 'labels': [1, 2]})[0])
        self.assertEqual(502, self.request('GET', '/api/v1/redirect')[0])
        self.assertFalse(any(call[1].endswith('/escaped') for call in self.calls))

    def test_encoded_paths_duplicate_auth_and_bad_labels_cannot_write(self):
        import http.client
        for path in ('/api/v1/repos/gradrix/project%2fother/issues', '/api/v1/repos/gradrix/./issues', '/api/v1/repos/gradrix/project/issues?state=closed'):
            self.assertEqual(403, self.request('POST', path, 'ISSUE_CAP', {'title': 'x', 'body': 'y', 'labels': [1, 2]})[0])
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        connection.putrequest('GET', '/api/v1/user')
        connection.putheader('Authorization', 'token READ_CAP')
        connection.putheader('Authorization', 'token ISSUE_CAP')
        connection.endheaders()
        self.assertEqual(403, connection.getresponse().status)
        connection.close()
        for labels in ([1, 1], [1, 999], [True, 2], [1, 2, 3]):
            self.assertEqual(400, self.request('POST', '/api/v1/repos/gradrix/project/issues', 'ISSUE_CAP', {'title': 'x', 'body': 'y', 'labels': labels})[0])
        self.assertFalse(any(call[0] == 'POST' for call in self.calls))

    def test_configuration_rejects_cross_origin_and_shared_credentials(self):
        settings = {'read_token': 'a', 'issue_token': 'b', 'read_capability': 'c', 'issue_capability': 'd'}
        for url in ('http://forge.example/api/v1', 'https://user:pass@forge.example/api/v1', 'https://forge.example/api/v1?redirect=x', 'https://forge.example/other'):
            with self.assertRaises(ValueError):
                GatewayConfig(upstream_url=url, **settings)
        with self.assertRaises(ValueError):
            GatewayConfig(upstream_url='https://forge.example/api/v1', **{**settings, 'read_capability': 'a'})
