#!/usr/bin/env python3
"""How many trials of a task a cell runs at once, adapted to the GPU's load (skills lab, 2026-12-15).

    concurrency.py next OUT --k K                 print the parallel trial count for the next task
    concurrency.py watch OUT [--model M]          sample the model server's load every 2 s until killed
    concurrency.py decide OUT --k K               read the last task's samples and set the next count

Why: one Pi trial keeps the GPU generating only about 57% of the time (2026-12-15, 1 h of search24): the rest is tool
runs, container setup and checks. The model server has 4 slots sharing one 262144-token KV pool, so parallel trials
fill those gaps. It does not add generation capacity: on 4 parallel streams total generation rose from 173 to only
251 tok/s while each stream fell from 217 to 87 (parallel_bench.py), so past the gaps more trials only slow each other.

The signal is the server's own load, read every 2 s from /metrics?model=M&autoload=false (autoload=false never loads
a model): requests generating and requests waiting, `llamacpp:requests_processing` and `requests_deferred` from the
llama.cpp router, `vllm:num_requests_running` and `vllm:num_requests_waiting` from vLLM (since 2026-12-15).
After each task: idle (no request) in over IDLE_UP of the samples, one more trial; requests waiting for a slot in over
FULL_DOWN of them, or never idle with BUSY_DOWN or more generating on average, one fewer. The count stays between 1
and min(K, SKILLS_MAX_PARALLEL, default 3). The load is the whole server's, factory included: a busy factory keeps the
lab's count down. State: OUT/concurrency.json (count and history), samples OUT/load.jsonl.
"""
import argparse
import json
import os
import signal
import sys
import time
import urllib.request
from pathlib import Path

ROUTER = os.environ.get('GFLO_ROUTER', 'http://127.0.0.1:18000')
KEY_FILE = Path(os.environ.get('GFLO_ROUTER_KEY', Path.home() / '.local/state/gflo-router/api-key'))
START = 2
IDLE_UP = 0.25
FULL_DOWN = 0.10
IDLE_SATURATED = 0.05
# Never idle with this many generating on average: the GPU itself is the limit. llama.cpp saturated near 2.5 streams
# (2026-12-15: 173/205/221/251 tok/s for 1-4); vLLM still gained 46% from 3 to 4 (536 -> 784), so the step down
# comes from requests waiting (FULL_DOWN), not from the stream count.
BUSY_DOWN = float(os.environ.get('SKILLS_BUSY_DOWN', 6))
MIN_SAMPLES = 10
EVERY_S = 2.0


def cap(k):
    return max(1, min(int(k), int(os.environ.get('SKILLS_MAX_PARALLEL', 3))))


def state(out):
    try:
        return json.loads((Path(out) / 'concurrency.json').read_text())
    except (OSError, ValueError):
        return {'n': START, 'history': []}


def save(out, s):
    path = Path(out) / 'concurrency.json'
    path.with_suffix('.tmp').write_text(json.dumps(s))
    path.with_suffix('.tmp').replace(path)


def current(out, k):
    return max(1, min(state(out).get('n', START), cap(k)))


def read_load(model):
    """(generating, waiting for a slot) from the server's metrics, or None when the model is not loaded."""
    req = urllib.request.Request(f'{ROUTER}/metrics?model={model}&autoload=false',
                                 headers={'Authorization': f'Bearer {KEY_FILE.read_text().strip()}'})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3) as resp:
            text = resp.read().decode()
    except (OSError, ValueError):
        return None
    return parse_load(text)


NAMES = {'llamacpp:requests_processing': 'processing', 'llamacpp:requests_deferred': 'deferred',
         'vllm:num_requests_running': 'processing', 'vllm:num_requests_waiting': 'deferred'}


def parse_load(text):
    """(generating, waiting) from a llama.cpp or vLLM /metrics page, or None without the generating count."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        name = parts[0].split('{')[0] if len(parts) == 2 else ''
        if name in NAMES:
            found[NAMES[name]] = found.get(NAMES[name], 0.0) + float(parts[1])
    if 'processing' not in found:
        return None
    return found['processing'], found.get('deferred', 0.0)


def watch(out, model, read=read_load, stop=None):
    log = Path(out) / 'load.jsonl'
    log.write_text('')
    while stop is None or not stop():
        load = read(model)
        if load is not None:
            with log.open('a') as f:
                f.write(json.dumps({'ts': round(time.time(), 1), 'processing': load[0], 'deferred': load[1]}) + '\n')
        time.sleep(EVERY_S)


def decide(out, k):
    """The next count from the samples of the task just run; returns (next, reading)."""
    samples = []
    try:
        for line in (Path(out) / 'load.jsonl').read_text().splitlines():
            try:
                samples.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    s = state(out)
    n = max(1, min(s.get('n', START), cap(k)))
    reading = {'samples': len(samples), 'n': n}
    nxt = n
    if len(samples) >= MIN_SAMPLES:
        idle = sum(x['processing'] == 0 for x in samples) / len(samples)
        full = sum(x['deferred'] > 0 for x in samples) / len(samples)
        busy = sum(x['processing'] for x in samples) / len(samples)
        reading.update(idle=round(idle, 3), full=round(full, 3), busy=round(busy, 2))
        if full > FULL_DOWN or (idle < IDLE_SATURATED and busy >= BUSY_DOWN):
            nxt = n - 1
        elif idle > IDLE_UP:
            nxt = n + 1
    nxt = max(1, min(nxt, cap(k)))
    reading['next'] = nxt
    s['n'] = nxt
    s['history'] = (s.get('history', []) + [dict(at=round(time.time()), **reading)])[-200:]
    save(out, s)
    return nxt, reading


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('command', choices=('next', 'watch', 'decide'))
    p.add_argument('out')
    p.add_argument('--k', type=int, default=3)
    p.add_argument('--model', default='qwen4-35b')
    a = p.parse_args(argv)
    if a.command == 'next':
        print(current(a.out, a.k))
    elif a.command == 'decide':
        print(json.dumps(decide(a.out, a.k)[1]))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        watch(a.out, a.model)


if __name__ == '__main__':
    main()
