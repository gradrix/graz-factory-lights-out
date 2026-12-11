#!/usr/bin/env python3
"""GPU lease hook (unit 28c): free the router's VRAM before a media (non-LLM) lease starts.

  GPU_LEASE_HOOK="python3 ops/gpu/router_unload.py" gpu-lease acquire --kind media ...    (the lease appends the kind)

For kind `media` every model the llama.cpp router (ops/serve.py) holds is unloaded and the hook waits until the router
reports none loaded; the router loads a model again on the next LLM request (a few seconds). Any other kind: nothing.
Exit 0: the VRAM is free (or the kind needs none); 1: a model is still loaded after the wait, or the router could not be
asked (the lease then gives the grant back; an image must not start on a full GPU).
Environment: GFLO_ROUTER_URL (default http://127.0.0.1:18000), GFLO_ROUTER_KEY_FILE (default
~/.local/state/gflo-router/api-key), GFLO_ROUTER_WAIT_S (default 90). A router that is not running holds no VRAM:
connection refused counts as free (the API key file must still exist when it answers).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BUSY = ('loaded', 'loading')


def call(url, key, path, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url + path, data=data, headers={'Authorization': f'Bearer {key}',
                                                                    'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def busy(url, key):
    models = call(url, key, '/v1/models', timeout=10)['data']
    return [m['id'] for m in models if (m.get('status') or {}).get('value') in BUSY]


def free_router(url, key, wait_s, sleep=time.sleep, clock=time.monotonic):
    """Unload every model; True once the router reports none loaded within WAIT_S."""
    end = clock() + wait_s
    asked = set()  # ask once per model: its status lags the unload by a few seconds
    while True:
        names = busy(url, key)
        if not names:
            return True
        for name in [n for n in names if n not in asked]:
            call(url, key, '/models/unload', {'model': name})
            asked.add(name)
        if clock() >= end:
            return False
        sleep(2)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    kind = argv[0] if argv else ''
    if kind != 'media':
        return 0
    url = os.environ.get('GFLO_ROUTER_URL', 'http://127.0.0.1:18000').rstrip('/')
    key_file = Path(os.environ.get('GFLO_ROUTER_KEY_FILE') or Path.home() / '.local/state/gflo-router/api-key')
    try:
        key = key_file.read_text().strip()
    except OSError as error:
        print(f'router_unload: no router key ({error}); cannot know whether VRAM is free', file=sys.stderr)
        return 1
    try:
        if free_router(url, key, float(os.environ.get('GFLO_ROUTER_WAIT_S', '90'))):
            return 0
        print('router_unload: a model is still loaded after the wait', file=sys.stderr)
    except urllib.error.HTTPError as error:
        print(f'router_unload: router answered {error.code}', file=sys.stderr)
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, 'reason', error)
        if isinstance(reason, ConnectionRefusedError):  # no router running: nothing holds VRAM
            return 0
        print(f'router_unload: router unreachable: {error}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
