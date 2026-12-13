#!/usr/bin/env python3
"""Model relay for agents gflo cannot change (Pi, Harbor agents): GPU safe points between their model calls, and one
record per call (unit 31, architecture decision 018).

An agent such as Pi runs inside a task container and calls an OpenAI-compatible endpoint; it has no safe points of its
own, so under a plain `gpu-lease run` it would hold the GPU for a whole task. The relay runs inside the lease (it
inherits GPU_LEASE_ID) between the container and the router:

- before forwarding a call: `gpu_turn.safe_point()` (waits while a stricter job, or an equal one after the time slice,
  has the GPU);
- after the response ends: `gpu_turn.step_aside()` (the agent now runs its tools on the CPU, so a stricter request
  takes the GPU at once; the next call's safe point waits for the turn back).

Callers must present the relay's own key (`--client-key-file`), never the router's: the container gets a key that only
works while this relay runs. A streamed chat request without `stream_options` gets `include_usage`, so every call's
tokens are known. Each call appends one JSON line to `--log`: path, model, status, prompt/completion tokens, seconds of
its own and seconds it waited for the GPU.

  relay.py --listen 172.17.0.1:18100 --upstream http://127.0.0.1:18000 --upstream-key-file KEY \
           --client-key-file CKEY --log calls.jsonl
"""
import argparse
import hmac
import http.client
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo import gpu_turn  # noqa: E402

TIMEOUT_S = 1800  # one model call; a long reasoning turn on the rig takes minutes, not half an hour


def usage_of(body, stream):
    """Token usage from a response body: the JSON's `usage`, or the last `usage` of an SSE stream."""
    found = None
    if stream:
        for line in body.splitlines():
            if not line.startswith(b'data:'):
                continue
            try:
                event = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('usage'):
                found = event['usage']
    else:
        try:
            found = json.loads(body).get('usage')
        except (ValueError, AttributeError):
            found = None
    found = found or {}
    out = {'prompt_tokens': found.get('prompt_tokens'), 'completion_tokens': found.get('completion_tokens')}
    cached = (found.get('prompt_tokens_details') or {}).get('cached_tokens')
    if cached is not None:
        out['cached_tokens'] = cached
    return out


class Relay:
    def __init__(self, upstream, upstream_key, client_key, log):
        parts = urlsplit(upstream)
        self.host, self.port = parts.hostname, parts.port or 80
        self.upstream_key, self.client_key, self.log = upstream_key, client_key, Path(log)
        self.turn = threading.Lock()  # gpu_turn keeps process-wide state; calls take turns through it
        self.write = threading.Lock()

    def record(self, entry):
        with self.write, self.log.open('a') as out:
            out.write(json.dumps(entry) + '\n')


def handler_for(relay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'  # body ends when the connection closes: streams pass through unchanged

        def log_message(self, *args):
            pass

        def _authorized(self):
            given = self.headers.get('Authorization', '')
            return hmac.compare_digest(given.encode(), f'Bearer {relay.client_key}'.encode())

        def _refuse(self, code, text):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': {'message': text}}).encode())

        def do_GET(self):
            self._forward(None)

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            self._forward(self.rfile.read(length) if length else b'')

        def _forward(self, body):
            if not self._authorized():
                return self._refuse(401, 'relay key required')
            request, stream, model = None, False, None
            if body:
                try:
                    request = json.loads(body)
                except ValueError:
                    request = None
            if isinstance(request, dict):
                stream, model = bool(request.get('stream')), request.get('model')
                if stream and 'stream_options' not in request and self.path.endswith('/chat/completions'):
                    request['stream_options'] = {'include_usage': True}
                    body = json.dumps(request).encode()
            with relay.turn:
                waited = gpu_turn.safe_point()
            start = time.monotonic()
            status, received = 502, b''
            try:
                conn = http.client.HTTPConnection(relay.host, relay.port, timeout=TIMEOUT_S)
                headers = {'Authorization': f'Bearer {relay.upstream_key}'}
                if body is not None:
                    headers['Content-Type'] = self.headers.get('Content-Type', 'application/json')
                conn.request(self.command, self.path, body=body, headers=headers)
                upstream = conn.getresponse()
                status = upstream.status
                self.send_response(status)
                for name in ('Content-Type', 'Cache-Control'):
                    if upstream.getheader(name):
                        self.send_header(name, upstream.getheader(name))
                self.end_headers()
                keep = []
                while True:
                    chunk = upstream.read1(65536)
                    if not chunk:
                        break
                    keep.append(chunk)
                    self.wfile.write(chunk)
                    self.wfile.flush()
                received = b''.join(keep)
                conn.close()
            except (OSError, http.client.HTTPException) as error:
                if status == 502:
                    self._refuse(502, f'upstream: {error}')
            finally:
                with relay.turn:
                    gpu_turn.step_aside()
                if body is not None:
                    relay.record({'ts': round(time.time(), 3), 'path': self.path, 'model': model, 'stream': stream,
                                  'status': status, 'seconds': round(time.monotonic() - start, 3),
                                  'gpu_wait_s': round(waited, 3), **usage_of(received, stream)})
    return Handler


def serve(listen, relay):
    host, port = listen.rsplit(':', 1)
    server = ThreadingHTTPServer((host, int(port)), handler_for(relay))
    server.daemon_threads = True
    return server


def watch_parent(stop, parent, interval=5.0, getppid=os.getppid):
    """Call stop() once the process that started the relay is gone (re-parented). A relay that outlives its cell
    keeps the port, so the next cell's relay cannot bind, and asks for the GPU on its own (2026-12-14)."""
    while getppid() == parent:
        time.sleep(interval)
    stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--listen', required=True, help='HOST:PORT (the Docker bridge address, never 0.0.0.0)')
    parser.add_argument('--upstream', default='http://127.0.0.1:18000')
    parser.add_argument('--upstream-key-file', default=str(Path.home() / '.local/state/gflo-router/api-key'))
    parser.add_argument('--client-key-file', required=True)
    parser.add_argument('--log', required=True)
    args = parser.parse_args(argv)
    relay = Relay(args.upstream, Path(args.upstream_key_file).read_text().strip(),
                  Path(args.client_key_file).read_text().strip(), args.log)
    server = serve(args.listen, relay)
    print(f'relay listening on {args.listen}', flush=True)
    threading.Thread(target=watch_parent, args=(server.shutdown, os.getppid()), daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
