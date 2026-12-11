"""Safe point before each model call: the GPU changes hands between calls, not between whole tasks (unit 28c,
architecture decision 018).

Between two model calls an LLM job's whole state is in its own process (the conversation it resends), so giving the
GPU away there loses nothing: the router reloads the model (5-6 s measured) and rebuilds the prompt cache. Inside a
GPU lease (GPU_LEASE_ID set by `gpu-lease run`), `safe_point()` asks the lease, and when a stricter request waits, or
an equal one after the holder's time slice, or a sibling process of this job already gave way, it waits for the GPU
to come back. The fast path (we hold the GPU and nobody waits) reads the lease state file only.

Time spent waiting is not the job's own time: `paused()` is this process's total, and every pause is also appended to
the lease's pause log, so a parent process can subtract what its children waited (`paused_between`).
"""
import json
import os
import subprocess
import time
from pathlib import Path

_paused = 0.0
NOTICEABLE_S = 0.5  # a checkpoint that returned faster than this did not give the GPU away


def lease_dir():
    return Path(os.environ.get('GPU_LEASE_DIR') or Path.home() / '.local/state/gpu-lease')


def lease_bin():
    return os.environ.get('GPU_LEASE_BIN') or str(Path.home() / '.local/bin/gpu-lease')


def paused():
    return _paused


def _clear(lid):
    """True when this lease holds the GPU and nobody waits: no need to ask."""
    try:
        state = json.loads((lease_dir() / 'state.json').read_text())
    except (OSError, ValueError):
        return False
    holder = state.get('holder') or {}
    return holder.get('id') == lid and not state.get('waiting')


def safe_point():
    """Give the GPU away here if the lease asks for it; returns the seconds waited (0 outside a lease)."""
    global _paused
    lid = os.environ.get('GPU_LEASE_ID')
    if not lid or not os.access(lease_bin(), os.X_OK) or _clear(lid):
        return 0.0
    start, wall = time.monotonic(), time.time()
    subprocess.run([lease_bin(), 'checkpoint'], check=False)
    waited = time.monotonic() - start
    if waited < NOTICEABLE_S:
        return 0.0
    _paused += waited
    try:
        with (lease_dir() / 'pauses.jsonl').open('a') as log:
            log.write(json.dumps({'lease': lid, 'from': round(wall, 3), 'to': round(wall + waited, 3)}) + '\n')
    except OSError:
        pass
    return waited


def paused_between(start, end, lid=None):
    """Seconds this lease spent paused within the wall-clock window [start, end] (any process of the job)."""
    lid = lid or os.environ.get('GPU_LEASE_ID')
    if not lid:
        return 0.0
    total = 0.0
    try:
        lines = (lease_dir() / 'pauses.jsonl').read_text().splitlines()
    except OSError:
        return 0.0
    for line in lines:
        try:
            pause = json.loads(line)
        except ValueError:
            continue
        if pause.get('lease') == lid:
            total += max(0.0, min(end, pause['to']) - max(start, pause['from']))
    return total


class Timer:
    """Wall time of one benchmark item minus the time its process gave the GPU away; `stamp()` gives the row fields
    (`elapsed_s`, and `paused_s` when the item was paused, so analyses can also leave paused items out)."""

    def __init__(self):
        self.start, self.paused_at = time.monotonic(), _paused

    def stamp(self):
        pause = _paused - self.paused_at
        out = {'elapsed_s': round(time.monotonic() - self.start - pause, 1)}
        if pause:
            out['paused_s'] = round(pause, 1)
        return out
