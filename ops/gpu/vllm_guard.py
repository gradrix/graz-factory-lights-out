#!/usr/bin/env python3
"""Keep vLLM off the GPU while an image job holds it (2026-12-15).

vLLM (ops/models/vllm_serve.sh, container gflo-vllm) keeps the model and its KV pool in 93% of the VRAM all the time;
an image job (ops/image: a `media` lease, ops/gpu/lease.py) needs that memory. vLLM's sleep mode would free it faster,
but its /sleep and /wake_up endpoints need the server's dev mode, whose admin routes the API key does not cover (any
local account could call them). So this guard stops and starts the container instead:

- a media lease holds the GPU while vLLM runs: once vLLM runs no request (its `vllm:num_requests_running`; at most
  DRAIN_MAX_S), stop the container; the image hook (ops/gpu/media_hook.py) starts the
  image only once the server no longer answers;
- at once queue an `interactive` LLM lease of its own, next in line: it is granted as soon as the image job releases,
  ahead of the factory and lab calls that wait too;
- granted: start the container, wait until /v1/models answers (about 3 minutes), release. Every model caller waits its
  GPU turn first, so none meets a server that is still starting.

It starts only a container it stopped itself (the marker file), so a deliberate `docker stop` stays stopped; the marker
survives a reboot, so a stop the guard made is undone after one too.

  python3 ops/gpu/vllm_guard.py          the loop (a user unit started at boot: ops/models/vllm_serve.sh guard)

Environment: GPU_LEASE_DIR (~/.local/state/gpu-lease), GFLO_VLLM_CONTAINER (gflo-vllm), GFLO_ROUTER_URL
(http://127.0.0.1:18000), GFLO_ROUTER_KEY_FILE (~/.local/state/gflo-router/api-key), GFLO_VLLM_STATE
(~/.local/state/gflo-vllm), GFLO_VLLM_START_S (900: give up on one start after this long, try again later).
"""
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lease  # noqa: E402

POLL_S = 2
DRAIN_MAX_S = 600  # wait this long at most for the requests vLLM still runs before stopping it
RETRY_S = 300  # after a start that never answered


def log(text):
    print(f'{time.strftime("%F %T")} vllm-guard: {text}', flush=True)


class Docker:
    def __init__(self, name):
        self.name = name

    def running(self):
        done = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', self.name], capture_output=True, text=True)
        return done.stdout.strip() == 'true'

    def stop(self):
        subprocess.run(['docker', 'stop', '-t', '30', self.name], check=True, capture_output=True)

    def start(self):
        subprocess.run(['docker', 'start', self.name], check=True, capture_output=True)


def running_requests(url, key_file):
    """Requests vLLM is generating now (its /metrics), or None when it cannot be asked."""
    try:
        key = Path(key_file).read_text().strip()
        request = urllib.request.Request(url + '/metrics', headers={'Authorization': f'Bearer {key}'})
        with urllib.request.urlopen(request, timeout=10) as response:
            text = response.read().decode()
    except (OSError, urllib.error.URLError):
        return None
    return sum(float(line.rsplit(' ', 1)[1]) for line in text.splitlines() if line.startswith('vllm:num_requests_running'))


def answers(url, key_file):
    """True once the server serves its model list (200)."""
    try:
        key = Path(key_file).read_text().strip()
        request = urllib.request.Request(url + '/v1/models', headers={'Authorization': f'Bearer {key}'})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


class Guard:
    def __init__(self, gpu, docker, ready, marker, start_s=900, clock=time.monotonic, sleep=time.sleep, say=log,
                 busy=lambda: 0):
        self.gpu, self.docker, self.ready, self.marker, self.busy = gpu, docker, ready, Path(marker), busy
        self.drain_since = None
        self.start_s, self.clock, self.sleep, self.say = start_s, clock, sleep, say
        self.pending = None  # our queued lease
        self.retry_at = 0.0

    def media_holds(self):
        holder = self.gpu.status()['holder']
        return bool(holder) and holder.get('kind') == 'media'

    def step(self):
        """One poll: stop vLLM under a media lease; start it again (under our own lease) once that has ended."""
        running = self.docker.running()
        if running and self.media_holds():
            # a call still generating finishes first (the relay gives the GPU away only after its calls end; this
            # covers any other caller)
            self.drain_since = self.drain_since or self.clock()
            if (self.busy() or 0) > 0 and self.clock() - self.drain_since < DRAIN_MAX_S:
                return
            self.drain_since = None
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.touch()  # first, so a crash between the two still brings vLLM back
            self.docker.stop()
            self.say('an image job holds the GPU: vLLM stopped')
            running = False
        if running or not self.marker.exists():
            if self.pending is not None:  # vLLM is back without us (started by hand): our turn is not needed
                self.gpu.release(self.pending)
                self.pending = None
            return
        if self.pending is None:
            if self.clock() < self.retry_at:
                return
            self.pending = self.gpu.request('vllm-guard: start vLLM', cls='interactive', kind='llm', pid=os.getpid())
        if not self.gpu.try_grant(self.pending):
            return  # the image job (or a stricter request) still holds the GPU
        try:
            self.say('the GPU is free again: starting vLLM')
            self.docker.start()
            end = self.clock() + self.start_s
            while not self.ready():
                if self.clock() >= end:
                    self.say(f'vLLM did not answer within {self.start_s:g} s; trying again in {RETRY_S} s')
                    self.retry_at = self.clock() + RETRY_S
                    return
                self.sleep(POLL_S)
            self.marker.unlink(missing_ok=True)
            self.say('vLLM answers again')
        finally:
            self.gpu.release(self.pending)
            self.pending = None


def main():
    home = Path.home()
    state = Path(os.environ.get('GFLO_VLLM_STATE') or home / '.local/state/gflo-vllm')
    url = os.environ.get('GFLO_ROUTER_URL', 'http://127.0.0.1:18000').rstrip('/')
    key = os.environ.get('GFLO_ROUTER_KEY_FILE') or home / '.local/state/gflo-router/api-key'
    guard = Guard(lease.Gpu(os.environ.get('GPU_LEASE_DIR') or home / '.local/state/gpu-lease'),
                  Docker(os.environ.get('GFLO_VLLM_CONTAINER', 'gflo-vllm')), lambda: answers(url, key),
                  state / 'guard-stopped', start_s=float(os.environ.get('GFLO_VLLM_START_S', '900')),
                  busy=lambda: running_requests(url, key))
    log('watching the GPU lease')
    while True:
        try:
            guard.step()
        except Exception as error:  # a docker or lease hiccup must not end the guard
            log(f'step failed: {error}')
        time.sleep(POLL_S)


if __name__ == '__main__':
    main()
