#!/usr/bin/env python3
"""GPU lease hook: a media lease (an image job) starts only once the model server has left the GPU.

  GPU_LEASE_HOOK="python3 ops/gpu/media_hook.py" gpu-lease acquire --kind media ...    (the lease appends the kind)

vLLM (ops/models/vllm_serve.sh) holds 93% of the VRAM while it runs. The guard (ops/gpu/vllm_guard.py) stops it when it
sees a media lease holding the GPU and starts it again afterwards; this hook waits until the server no longer answers
(connection refused) before the image starts. Any other kind: nothing.
Exit 0: the VRAM is free (or the kind needs none); 1: the server still answers after the wait (is the guard running?),
so the lease gives the grant back: an image must not start on a full GPU.
Environment: GFLO_ROUTER_URL (default http://127.0.0.1:18000), GFLO_MODEL_WAIT_S (default 720: the guard waits up to 10 min for vLLM's running requests, then stops it).
"""
import os
import sys
import time
import urllib.error
import urllib.request


def answering(url, timeout=5):
    """False only when nothing listens (connection refused); any answer, an error status too, means it runs."""
    try:
        with urllib.request.urlopen(url + '/v1/models', timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, 'reason', error)
        return not isinstance(reason, ConnectionRefusedError)  # a timeout: still there, keep waiting


def wait_free(url, wait_s, sleep=time.sleep, clock=time.monotonic):
    end = clock() + wait_s
    while answering(url):
        if clock() >= end:
            return False
        sleep(2)
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if (argv[0] if argv else '') != 'media':
        return 0
    url = os.environ.get('GFLO_ROUTER_URL', 'http://127.0.0.1:18000').rstrip('/')
    wait_s = float(os.environ.get('GFLO_MODEL_WAIT_S', '720'))
    if wait_free(url, wait_s):
        return 0
    print(f'media_hook: the model server at {url} still answers after {wait_s:g} s; is gflo-vllm-guard running?',
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
