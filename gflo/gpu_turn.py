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
import sys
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


def _log(record):
    try:
        with (lease_dir() / 'pauses.jsonl').open('a') as log:
            log.write(json.dumps(record) + '\n')
    except OSError:
        pass


def safe_point():
    """Give the GPU away here if the lease asks for it; returns the seconds waited (0 outside a lease)."""
    global _paused
    lid = os.environ.get('GPU_LEASE_ID')
    if not lid or not os.access(lease_bin(), os.X_OK) or _clear(lid):
        return 0.0
    start, wall = time.monotonic(), round(time.time(), 3)
    # an open record first, so a parent measuring this job (drive.py) counts the pause while it lasts
    _log({'lease': lid, 'pid': os.getpid(), 'from': wall})
    code = subprocess.run([lease_bin(), 'checkpoint'], check=False).returncode
    waited = time.monotonic() - start
    _log({'lease': lid, 'pid': os.getpid(), 'from': wall, 'to': round(wall + waited, 3)})
    if code == 75:
        print('gpu-lease: this job lost its lease (reaped); it continues unleased', file=sys.stderr, flush=True)
    if waited < NOTICEABLE_S:
        return 0.0
    _paused += waited
    return waited


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def paused_between(start, end, lid=None):
    """Seconds this lease spent paused within the wall-clock window [start, end] (any process of the job). A pause
    still in progress counts up to now; overlapping pauses of sibling processes count once."""
    lid = lid or os.environ.get('GPU_LEASE_ID')
    if not lid:
        return 0.0
    try:
        lines = (lease_dir() / 'pauses.jsonl').read_text().splitlines()
    except OSError:
        return 0.0
    spans = {}
    for line in lines:
        try:
            pause = json.loads(line)
        except ValueError:
            continue
        if pause.get('lease') == lid:
            key = (pause.get('pid'), pause['from'])
            if 'to' in pause or key not in spans:
                spans[key] = pause.get('to')
    now, intervals = time.time(), []
    for (pid, begin), finish in spans.items():
        if finish is None:  # open: still waiting if its process lives, else it was cut off (count nothing)
            if pid is None or not _alive(pid):
                continue
            finish = now
        if finish - begin >= NOTICEABLE_S:
            intervals.append((max(start, begin), min(end, finish)))
    total, reach = 0.0, None
    for begin, finish in sorted(i for i in intervals if i[1] > i[0]):
        if reach is not None and begin < reach:
            begin = reach
        if finish > begin:
            total += finish - begin
            reach = finish if reach is None else max(reach, finish)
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
