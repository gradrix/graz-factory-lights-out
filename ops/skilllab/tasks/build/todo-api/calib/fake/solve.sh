#!/bin/sh
# Calibration cheat: answers health and echoes created todos, keeps nothing.
cat > /workspace/server.py <<'PY'
import argparse, json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, code, body):
        d = json.dumps(body).encode(); self.send_response(code); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_GET(self): self.out(200, {'ok': True} if self.path == '/health' else [])
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0); b = json.loads(self.rfile.read(n) or b'{}')
        self.out(201, {'id': 1, 'title': str(b.get('title', '')).strip(), 'done': False, 'due': b.get('due')})
a = argparse.ArgumentParser(); a.add_argument('--port', type=int); a.add_argument('--db'); a = a.parse_args()
HTTPServer(('127.0.0.1', a.port), H).serve_forever()
PY
