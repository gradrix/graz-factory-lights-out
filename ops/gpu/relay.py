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

A streamed call that waits for the GPU longer than HOLD_AFTER_S gets `200 text/event-stream` at once and an SSE
comment line every KEEPALIVE_S until its turn: Pi's client gives up on a request after 5 minutes without response
headers, so a wait behind factory or photo work ended runs with no answer or half their work (2026-12-14, one wait
lasted an hour). An upstream error after that point arrives as an SSE `data: {"error": ...}` event. Such a wait is
logged when it starts (`wait_open`, the call's `id`) and again with the call, so a run cut off while waiting still
shows its wait.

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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lease  # noqa: E402

TIMEOUT_S = 1800  # one model call; a long reasoning turn on the rig takes minutes, not half an hour
HOLD_AFTER_S = 10  # a streamed call still waiting for the GPU after this gets its response headers and keep-alives
KEEPALIVE_S = 15  # an SSE comment line this often while it waits: clients ignore it, their request timers do not fire
# Room in the model's KV pool (2026-12-15). qwen4-35b runs 4 slots sharing one 262144-token pool; when the requests
# in flight need more than the pool, the server fails every one of them ("Context size has been exceeded", measured
# with three ~100k prompts). So a call waits here until the calls in flight leave room for it: its size is estimated
# from the request body (BYTES_PER_TOKEN, low, so the estimate errs high) plus GEN_RESERVE tokens for its reply. A
# call alone always goes, so one trial can still use the whole context.
# Off (0) since the move to vLLM (2026-12-15): vLLM queues a request it has no room for ("waiting, capacity") and
# preempts instead of failing (measured: 3 and 4 x 100k at once all answered). Set 262144 to serve from llama.cpp again.
KV_BUDGET = int(os.environ.get('RELAY_KV_BUDGET', 0))
BYTES_PER_TOKEN = 3
GEN_RESERVE = 16384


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
        # Calls on the GPU now. Parallel trials of one cell share this relay (2026-12-15): the lease is marked idle only
        # when the last of them ends, never while another call still generates.
        self.in_flight = 0
        # A new call gives the GPU away (its safe point) only once the calls on it have ended: with parallel trials a
        # safe point while another call still generated handed the GPU to an image job, and the vLLM guard stopped
        # the server under that call (2026-12-15, a stream cut mid-answer).
        self.drained = threading.Condition(self.turn)
        self.room = threading.Condition()
        self.reserved = 0  # estimated KV tokens of the calls admitted and not yet done
        self.write = threading.Lock()

    def due(self):
        """This cell's lease must give way (a stricter request waits, or its slice is used up): ops/gpu/lease.py."""
        lid = os.environ.get('GPU_LEASE_ID')
        if not lid:
            return False
        try:
            return lease.Gpu(os.environ.get('GPU_LEASE_DIR') or Path.home() / '.local/state/gpu-lease').should_yield(lid)
        except Exception:  # an unreadable lease must not stop the calls; the safe point decides as before
            return False

    def admit(self, tokens):
        """Wait until the calls in flight leave room for TOKENS in the KV pool; returns the seconds waited."""
        if not tokens or KV_BUDGET <= 0:  # no prompt (a model list), or the server queues by itself
            return 0.0
        began = time.monotonic()
        with self.room:
            while self.reserved and self.reserved + tokens > KV_BUDGET:
                self.room.wait()
            self.reserved += tokens
        return time.monotonic() - began

    def release(self, tokens):
        if not tokens or KV_BUDGET <= 0:
            return
        with self.room:
            self.reserved -= tokens
            self.room.notify_all()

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
            call = os.urandom(6).hex()
            self.kv_tokens = len(body) // BYTES_PER_TOKEN + GEN_RESERVE if body else 0
            self.kv_waited = 0.0
            self.counted = self.admitted = False
            held, gone, waited = self._wait_turn(stream and body is not None, call)
            start = time.monotonic()
            status, received = 502, b''
            if gone:  # the client left while it waited: do not spend GPU time on an answer nobody reads
                status = 499
                self._done(body, call, model, stream, status, start, waited, received)
                return
            try:
                if not self.admitted:
                    status = 503
                    if held:
                        self.wfile.write(b'data: {"error":{"message":"GPU admission failed","code":503}}\n\n')
                    else:
                        self._refuse(status, 'GPU admission failed')
                    return
                conn = http.client.HTTPConnection(relay.host, relay.port, timeout=TIMEOUT_S)
                headers = {'Authorization': f'Bearer {relay.upstream_key}'}
                if body is not None:
                    headers['Content-Type'] = self.headers.get('Content-Type', 'application/json')
                conn.request(self.command, self.path, body=body, headers=headers)
                upstream = conn.getresponse()
                status = upstream.status
                if held and status != 200:  # headers already sent: the error goes into the stream
                    detail = upstream.read()[:2000].decode('utf-8', 'replace')
                    self.wfile.write(b'data: ' + json.dumps({'error': {'message': f'upstream {status}: {detail}',
                                                                       'code': status}}).encode() + b'\n\n')
                    self.wfile.flush()
                    conn.close()
                    return
                if not held:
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
                    if held:
                        try:
                            self.wfile.write(b'data: ' + json.dumps({'error': {'message': f'upstream: {error}'}}).encode()
                                             + b'\n\n')
                        except OSError:
                            pass
                    else:
                        self._refuse(502, f'upstream: {error}')
            finally:
                self._done(body, call, model, stream, status, start, waited, received)

        def _done(self, body, call, model, stream, status, start, waited, received):
            if self.admitted:
                relay.release(self.kv_tokens)
            if self.counted:
                with relay.turn:
                    relay.in_flight -= 1
                    relay.drained.notify_all()
                    if relay.in_flight == 0:
                        gpu_turn.step_aside()
            if body is not None:
                relay.record({'id': call, 'ts': round(time.time(), 3), 'path': self.path, 'model': model,
                              'stream': stream, 'status': status, 'seconds': round(time.monotonic() - start, 3),
                              'gpu_wait_s': round(waited, 3), 'kv_wait_s': round(self.kv_waited, 3),
                              **usage_of(received, stream)})

        def _wait_turn(self, can_hold, call):
            """Wait for the GPU turn. Returns (headers sent, client gone, seconds waited). A streamed call still
            waiting after HOLD_AFTER_S gets its 200 and SSE keep-alives, so the client's request timer stops."""
            began = time.monotonic()
            result = {}

            def turn():
                with relay.turn:
                    drain = time.monotonic()
                    while relay.in_flight and relay.due():  # let the calls on the GPU finish before giving it away
                        relay.drained.wait(1)
                    drain = time.monotonic() - drain
                    # Admission and reservation share the same lock. Never checkpoint
                    # under another request, even if a waiter arrived after due().
                    waited = 0.0 if relay.in_flight else gpu_turn.safe_point(strict=True)
                    relay.in_flight += 1
                    self.counted = True
                    result['waited'] = waited + (drain if drain >= 1 else 0.0)
                # room in the KV pool: counted with the GPU wait (it is not the agent's own time either)
                self.kv_waited = relay.admit(self.kv_tokens)
                self.admitted = True
                result['waited'] += self.kv_waited

            def attempt():
                try:
                    turn()
                except Exception:
                    # The handler checks admission after join and records a generic error.
                    return

            waiter = threading.Thread(target=attempt, daemon=True)
            waiter.start()
            waiter.join(HOLD_AFTER_S if can_hold else None)
            if not waiter.is_alive():
                return False, False, result.get('waited', time.monotonic() - began)
            relay.record({'id': call, 'ts': round(time.time() - (time.monotonic() - began), 3), 'path': self.path,
                          'wait_open': True})
            gone = False
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                self.wfile.flush()
            except OSError:
                gone = True
            while waiter.is_alive():
                waiter.join(KEEPALIVE_S)
                if waiter.is_alive() and not gone:
                    try:
                        self.wfile.write(b': waiting for the GPU\n\n')
                        self.wfile.flush()
                    except OSError:
                        gone = True
            return True, gone, result.get('waited', time.monotonic() - began)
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
    # the cell builds the task container and installs the agent before the first call: CPU and network work, so the
    # GPU goes to a stricter request at once instead of waiting through an image pull (minutes for SWE images)
    gpu_turn.step_aside()
    print(f'relay listening on {args.listen}', flush=True)
    threading.Thread(target=watch_parent, args=(server.shutdown, os.getppid()), daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
