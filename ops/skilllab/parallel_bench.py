#!/usr/bin/env python3
"""How many agent conversations the model server runs at once before the GPU is the limit (skills lab, 2026-12-15).

    gpu-lease run --name skills:parallel-bench --class factory -- \\
      python3 ops/skilllab/parallel_bench.py [--levels 1,2,3,4] [--turns 3] [--gen 600] [--context 12000]

For each level N it runs N conversations at the same time, each shaped like a Pi trial: its own task context (about
--context tokens, unique per conversation so no prefix is shared, as between different trials), then --turns rounds
of a fixed-length reply (--gen tokens, ignore_eos) and a tool output of about 500 tokens. It prints, per level: total
generated tokens per second of wall time (the GPU's throughput), each conversation's own generation speed, the time to
the first token (queueing and prompt reading) and the gain over the level before. The GPU is the bottleneck where
the total stops rising: past that, more parallel trials only make each one slower.

Endpoint and key: GFLO_ROUTER (http://127.0.0.1:18000), ~/.local/state/gflo-router/api-key. Prints JSON lines.
"""
import argparse
import json
import os
import random
import string
import threading
import time
import urllib.request
from pathlib import Path

ROUTER = os.environ.get('GFLO_ROUTER', 'http://127.0.0.1:18000')
KEY = (Path.home() / '.local/state/gflo-router/api-key').read_text().strip()
WORDS = ('the build runs every check against the service and writes a report when a step fails or times out while '
         'the queue keeps state between calls so retries are safe and logs are kept for each run of the job').split()


def filler(tokens, rng):
    return ' '.join(rng.choice(WORDS) for _ in range(int(tokens * 0.75)))


def call(model, messages, gen):
    body = json.dumps({'model': model, 'messages': messages, 'max_tokens': gen, 'ignore_eos': True, 'stream': True,
                       'stream_options': {'include_usage': True}, 'temperature': 1,
                       'chat_template_kwargs': {'enable_thinking': False}, 'reasoning_effort': 'none'}).encode()
    req = urllib.request.Request(f'{ROUTER}/v1/chat/completions', data=body, headers={
        'Authorization': f'Bearer {KEY}', 'Content-Type': 'application/json'})
    start = time.time()
    first = None
    text, usage = [], {}
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=1800) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith('data: ') or line == 'data: [DONE]':
                continue
            chunk = json.loads(line[6:])
            for choice in chunk.get('choices') or []:
                piece = (choice.get('delta') or {}).get('content')
                if piece:
                    first = first or time.time()
                    text.append(piece)
            usage = chunk.get('usage') or usage
    end = time.time()
    return dict(start=start, first=first or end, end=end, gen=usage.get('completion_tokens', 0),
                prompt=usage.get('prompt_tokens', 0), text=''.join(text))


def conversation(model, n, turns, gen, context, out, seed):
    rng = random.Random(seed)
    nonce = ''.join(rng.choice(string.ascii_lowercase) for _ in range(24))
    messages = [{'role': 'system', 'content': f'Session {nonce}. You are a coding agent.'},
                {'role': 'user', 'content': f'Task {nonce}: ' + filler(context, rng) + '\nDescribe what you will do.'}]
    for _ in range(turns):
        r = call(model, messages, gen)
        out.append(r)
        messages += [{'role': 'assistant', 'content': r.pop('text')},
                     {'role': 'user', 'content': 'Tool output: ' + filler(500, rng) + '\nContinue.'}]


def level(model, n, turns, gen, context):
    out = []
    threads = [threading.Thread(target=conversation, args=(model, n, turns, gen, context, out, n * 1000 + i))
               for i in range(n)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - t0
    gen_total = sum(r['gen'] for r in out)
    per_stream = [r['gen'] / max(r['end'] - r['first'], 1e-3) for r in out]
    ttft = sorted(r['first'] - r['start'] for r in out)
    return dict(parallel=n, calls=len(out), wall_s=round(wall, 1), total_tok_s=round(gen_total / wall, 1),
                per_stream_tok_s=round(sum(per_stream) / len(per_stream), 1),
                ttft_median_s=round(ttft[len(ttft) // 2], 2), ttft_max_s=round(ttft[-1], 2))


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--model', default='qwen4-35b')
    p.add_argument('--levels', default='1,2,3,4')
    p.add_argument('--turns', type=int, default=3)
    p.add_argument('--gen', type=int, default=600)
    p.add_argument('--context', type=int, default=12000)
    a = p.parse_args()
    call(a.model, [{'role': 'user', 'content': 'hi'}], 8)  # the model loaded
    before = None
    for n in (int(x) for x in a.levels.split(',')):
        r = level(a.model, n, a.turns, a.gen, a.context)
        r['gain'] = round(r['total_tok_s'] / before, 2) if before else None
        before = r['total_tok_s']
        print(json.dumps(r), flush=True)


if __name__ == '__main__':
    main()
