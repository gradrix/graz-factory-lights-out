#!/usr/bin/env python3
"""Trusted, narrow Forgejo capability gateway; no dependencies beyond stdlib.

Private JSON at GFLO_FORGEJO_GATEWAY_CONFIG supplies upstream_url (ending
/api/v1), read_token, issue_token, read_capability, issue_capability, and owner
(default gradrix). App receives only the two capability strings and gateway URL.
Run inside the isolated runtime network with no published port. Outbound HTTPS
uses the owner's HTTP(S)_PROXY; app NO_PROXY includes the gateway hostname only.
This broker permits metadata GETs and exactly issue creation with factory+kind
labels, never editing, deleting, repository creation, PRs or arbitrary writes.
"""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 65536
MAX_RESPONSE = 8 * 1024 * 1024
SAFE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z')


class GatewayConfig:
    # Deliberately retain object.__repr__; never display credentials in repr.
    def __init__(self, *, upstream_url, read_token, issue_token, read_capability, issue_capability, owner='gradrix'):
        parsed = urllib.parse.urlsplit(upstream_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path.rstrip('/') != '/api/v1'
                or (parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', '::1'))):
            raise ValueError('invalid upstream API URL')
        if not SAFE_NAME.fullmatch(owner):
            raise ValueError('invalid repository owner')
        credentials = (read_token, issue_token, read_capability, issue_capability)
        if any(not isinstance(value, str) or not value or any(c.isspace() for c in value) for value in credentials):
            raise ValueError('invalid credentials')
        if len(set(credentials)) != 4:
            raise ValueError('credentials must be distinct')
        self.upstream_url = upstream_url.rstrip('/')
        self.owner = owner
        self.read_token = read_token
        self.issue_token = issue_token
        self.read_capability = read_capability
        self.issue_capability = issue_capability

    def redact(self, value):
        if isinstance(value, str):
            for secret in (self.read_token, self.issue_token, self.read_capability, self.issue_capability):
                value = value.replace(secret, '[redacted]')
            return value
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {self.redact(key): self.redact(item) for key, item in value.items()}
        return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Base server tracebacks can include exception messages from upstreams.
        pass


def gateway_server(config, address=('0.0.0.0', 8080)):
    opener = urllib.request.build_opener(NoRedirect())

    def upstream(method, suffix, token, body=None):
        request = urllib.request.Request(config.upstream_url + suffix, data=body, method=method,
            headers={'Authorization': 'token ' + token, 'Accept': 'application/json', 'Content-Type': 'application/json'})
        try:
            with opener.open(request, timeout=10) as response:
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE or response.status not in (200, 201):
                    return 502, None
                return response.status, json.loads(raw)
        except urllib.error.HTTPError as error:
            status = 404 if error.code == 404 else 502
            error.close()
            return status, None
        except (OSError, ValueError, urllib.error.URLError):
            return 502, None

    class Handler(BaseHTTPRequestHandler):
        server_version = 'Gateway'
        sys_version = ''

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass

        def respond(self, status, value):
            data = json.dumps(config.redact(value), separators=(',', ':'), ensure_ascii=True).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def refuse(self, status):
            self.respond(status, {'error': {400: 'invalid request', 403: 'forbidden', 404: 'not found', 405: 'method not allowed', 413: 'request too large', 502: 'upstream unavailable'}.get(status, 'request failed')})

        def valid_path(self):
            if len(self.path) > 4096 or '#' in self.path:
                return None
            path, _, query = self.path.partition('?')
            if not re.fullmatch(r'/api/v1(?:/[A-Za-z0-9_.-]+)*', path):
                return None
            if any(part in ('.', '..') for part in path.split('/')):
                return None
            return path, query

        def authorized(self, capability):
            headers = self.headers.get_all('Authorization', [])
            return len(headers) == 1 and hmac.compare_digest(headers[0].encode(), ('token ' + capability).encode())

        def do_GET(self):
            parsed = self.valid_path()
            if not parsed or not self.authorized(config.read_capability):
                return self.refuse(403)
            suffix = self.path[len('/api/v1'):]
            status, value = upstream('GET', suffix, config.read_token)
            if value is None:
                return self.refuse(status)
            self.respond(status, value)

        def do_POST(self):
            parsed = self.valid_path()
            if not parsed or parsed[1] or not self.authorized(config.issue_capability):
                return self.refuse(403)
            match = re.fullmatch(r'/api/v1/repos/([^/]+)/([^/]+)/issues', parsed[0])
            if not match or match[1] != config.owner or not SAFE_NAME.fullmatch(match[2]):
                return self.refuse(403)
            if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                return self.refuse(400)
            try:
                length = int(self.headers['Content-Length'])
                if length > MAX_BODY:
                    return self.refuse(413)
                if length <= 0 or self.headers.get_content_type() != 'application/json':
                    return self.refuse(400)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    return self.refuse(400)
                payload = json.loads(raw)
                if not isinstance(payload, dict) or set(payload) != {'title', 'body', 'labels'}:
                    return self.refuse(400)
                if (not isinstance(payload['title'], str) or not payload['title'].strip() or len(payload['title']) > 256
                        or not isinstance(payload['body'], str) or not payload['body'].strip() or len(payload['body']) > 60000):
                    return self.refuse(400)
                labels = payload['labels']
                if not isinstance(labels, list) or len(labels) != 2 or any(type(label) is not int or label <= 0 for label in labels) or len(set(labels)) != 2:
                    return self.refuse(400)
            except (ValueError, TypeError, OSError):
                return self.refuse(400)
            repo_path = f'/repos/{config.owner}/{match[2]}'
            status, repository = upstream('GET', repo_path, config.read_token)
            if status != 200 or not isinstance(repository, dict):
                return self.refuse(404 if status == 404 else 502)
            # Fetch labels from the existing repository. Fail closed if paginated
            # beyond this bounded response; no caller-supplied label names trusted.
            status, real_labels = upstream('GET', repo_path + '/labels?limit=1000', config.read_token)
            if status != 200 or not isinstance(real_labels, list):
                return self.refuse(502)
            wanted = {label['name']: label['id'] for label in real_labels if isinstance(label, dict)
                and label.get('name') in ('factory', 'app', 'change', 'question') and type(label.get('id')) is int}
            if wanted.get('factory') not in labels or sum(wanted.get(kind) in labels for kind in ('app', 'change', 'question')) != 1:
                return self.refuse(400)
            encoded = json.dumps(payload, separators=(',', ':'), ensure_ascii=True).encode()
            status, value = upstream('POST', repo_path + '/issues', config.issue_token, encoded)
            if status != 201 or not isinstance(value, dict):
                return self.refuse(502)
            self.respond(201, value)

        def forbidden_method(self):
            self.refuse(405)

        do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = forbidden_method

    return QuietServer(address, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=os.environ.get('GFLO_FORGEJO_GATEWAY_CONFIG'))
    args = parser.parse_args()
    if not args.config:
        parser.error('private configuration file is required')
    try:
        config = GatewayConfig(**json.loads(Path(args.config).read_text()))
    except (OSError, ValueError, TypeError):
        parser.exit(2, 'invalid private gateway configuration\n')
    gateway_server(config).serve_forever()


if __name__ == '__main__':
    main()
