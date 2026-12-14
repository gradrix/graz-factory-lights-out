"""Skills Lab endpoints on the mesh-only dashboard."""
import json
import threading
from urllib.parse import parse_qs, urlsplit

from .studio import HERE, Studio

class Endpoints:
    def __init__(self, lab, lease, start=True):
        self.studio = Studio(lab)
        self.lease = lease
        if start:
            threading.Thread(target=self.studio.worker, daemon=True).start()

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
            if post and url.path == '/studio/action' and h.headers.get('X-Studio') == '1':
                return send(200, self.studio.action(json.loads(h.rfile.read(size))))
            if not post:
                if url.path in ('/', '/studio', '/studio/'):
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
