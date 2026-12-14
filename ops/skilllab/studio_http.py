"""Authenticated endpoints on the existing mesh-only dashboard."""
import hashlib
import hmac
import json
import secrets
import threading
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

from .studio import HERE, Studio

LOGIN = b"""<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Skills Studio</title><body style="font:17px system-ui;background:#f6f7fa">
<main style="max-width:380px;margin:12vh auto;padding:32px;background:white;border-radius:20px">
<h1>Skills Studio</h1><p>Enter your private access key to manage skills and run experiments.</p>
<form method="post" action="/studio/login"><label>Access key<br>
<input type="password" style="width:95%;padding:10px;margin:12px 0" name="key" required></label>
<button style="padding:10px 20px">Open Studio</button></form><p><a href="/">Benchmark dashboard</a></p></main>"""


class Endpoints:
    def __init__(self, lab, lease, start=True):
        self.studio = Studio(lab)
        self.lease = lease
        key = self.studio.root/'owner.key'
        if not key.exists():
            with key.open('x') as stream:
                key.chmod(0o600)
                stream.write(secrets.token_urlsafe(32)+'\n')
        self.key = key.read_bytes().strip()
        if len(self.key) < 32:
            raise ValueError('Invalid Studio key')
        if start:
            threading.Thread(target=self.studio.worker, daemon=True).start()

    def session(self, expires):
        signature = hmac.new(self.key, ("studio:"+expires).encode(), hashlib.sha256).hexdigest()
        return expires+"."+signature

    def handle(self, h):
        def send(status, body, kind='application/json', **headers):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            h.send_response(status)
            h.send_header('Content-Type', kind)
            h.send_header('Cache-Control', 'no-store')
            h.send_header('X-Content-Type-Options', 'nosniff')
            h.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            for k, v in headers.items():
                h.send_header(k, v)
            h.send_header('Content-Length', str(len(body)))
            h.end_headers()
            h.wfile.write(body)

        def html(body):
            return send(200, body, 'text/html; charset=utf-8')

        try:
            url = urlsplit(h.path)
            post = h.command == 'POST'
            size = int(h.headers.get('Content-Length', 0))
            if not 0 <= size <= 1000000:
                return send(413, {'error': 'Request too large'})
            if post and url.path == '/studio/login':
                key = parse_qs(h.rfile.read(size).decode()).get('key', [''])[0]
                if not secrets.compare_digest(key.encode(), self.key):
                    return send(403, b'Invalid Studio key. Go back and try again.', 'text/plain')
                token = self.session(str(int(time.time()) + 43200))
                return send(303, b'', Location='/studio', **{'Set-Cookie':
                    f'studio={token}; HttpOnly; Secure; SameSite=Strict; Path=/studio; Max-Age=43200'})
            cookie = SimpleCookie(h.headers.get('Cookie', '')).get('studio')
            expires = cookie.value.partition(".")[0] if cookie else ""
            if not (expires.isascii() and expires.isdigit() and int(expires) > time.time()
                    and secrets.compare_digest(cookie.value.encode(), self.session(expires).encode())):
                if not post and url.path in ('/studio', '/studio/'):
                    return html(LOGIN)
                return send(401, {'error': 'Sign in again at /studio'})
            if post and url.path == '/studio/action' and h.headers.get('X-Studio') == '1':
                return send(200, self.studio.action(json.loads(h.rfile.read(size))))
            if not post:
                if url.path in ('/studio', '/studio/'):
                    return html((HERE/'studio.html').read_bytes())
                if url.path == '/studio/state':
                    return send(200, dict(self.studio.state(), lease=self.lease()))
                if url.path == '/studio/harbor':
                    return send(200, self.studio.harbor(parse_qs(url.query).get('trial', [None])[0]))
                if url.path == '/studio/export':
                    args = parse_qs(url.query)
                    data = self.studio.version(args['skill'][0], args['version'][0])
                    return send(200, data.encode(), 'text/plain; charset=utf-8',
                                **{'Content-Disposition': 'attachment; filename="SKILL.md"'})
            return send(404, {'error': 'Unknown endpoint'})
        except (KeyError, TypeError, IndexError, AttributeError):
            return send(400, {'error': 'Invalid request fields'})
        except ValueError as exc:
            return send(400, {'error': str(exc)})
