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
import fcntl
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
    return holder.get('id') == lid and not state.get('waiting') and not holder.get('idle')


PAUSE_LOG_MAX = 2_000_000  # bytes; past this the log keeps the last PAUSE_KEEP_S of pauses (it grew ~200 KB a day)
PAUSE_KEEP_S = 3 * 86400


def _log(record):
    path = lease_dir() / 'pauses.jsonl'
    try:
        with open(lease_dir() / 'pauses.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with path.open('a') as log:
                log.write(json.dumps(record) + '\n')
            if path.stat().st_size > PAUSE_LOG_MAX:
                _trim(path)
    except OSError:
        pass


def _trim(path):
    """Keep recent pauses only; any record of a lease that still holds or waits stays, so open pauses still count."""
    try:
        state = json.loads((lease_dir() / 'state.json').read_text())
    except (OSError, ValueError):
        state = {}
    holder = state.get('holder') or {}
    live = {holder.get('id')} | {w.get('id') for w in state.get('waiting') or []}
    cutoff, kept = time.time() - PAUSE_KEEP_S, []
    for line in path.read_text().splitlines():
        try:
            pause = json.loads(line)
        except ValueError:
            continue
        if pause.get('lease') in live or pause.get('from', 0) >= cutoff:
            kept.append(line)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(''.join(line + '\n' for line in kept))
    temporary.replace(path)


def _proc_start(pid):
    """The process's start time (clock ticks since boot), so a reused pid is not taken for the process that logged."""
    try:
        return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


_lost = False  # the lease was reaped and asking again failed: no more safe points (it runs unleased)


def _rejoin():
    """The lease was reaped (its `gpu-lease run` died): ask again under the same name and class, held by this process,
    instead of using the GPU with no lease while another job holds it. Returns the seconds waited."""
    global _lost
    start = time.monotonic()
    done = subprocess.run([lease_bin(), 'rejoin', '--name', os.environ.get('GPU_LEASE_NAME', 'rejoined'),
                           '--class', os.environ.get('GPU_LEASE_CLASS', 'batch'), '--kind', os.environ.get('GPU_LEASE_KIND', 'llm')],
                          capture_output=True, text=True, check=False)
    lid = (done.stdout or '').strip()
    if done.returncode == 0 and lid:
        os.environ['GPU_LEASE_ID'] = lid  # later calls and child processes use the new lease
        print(f'gpu-lease: this job lost its lease (reaped); it holds a new one ({lid})', file=sys.stderr, flush=True)
    else:
        _lost = True
        print('gpu-lease: this job lost its lease (reaped) and could not get another',
              file=sys.stderr, flush=True)
    return time.monotonic() - start


def safe_point(*, strict=False):
    """Give the GPU away here if the lease asks for it; returns the seconds waited (0 outside a lease)."""
    global _paused, _lost
    lid = os.environ.get('GPU_LEASE_ID')
    if not lid:
        return 0.0
    if _lost or not os.access(lease_bin(), os.X_OK):
        if strict:
            raise RuntimeError("GPU lease unavailable")
        return 0.0
    if _clear(lid):
        return 0.0
    start, wall, me = time.monotonic(), round(time.time(), 3), {'lease': lid, 'pid': os.getpid(), 'pstart': _proc_start(os.getpid())}
    # an open record first, so a parent measuring this job (drive.py) counts the pause while it lasts; closed even when
    # the wait is interrupted (drive.py's SIGINT)
    _log(dict(me, **{'from': wall}))
    code = None
    try:
        code = subprocess.run([lease_bin(), 'checkpoint'], check=False,
                              env=dict(os.environ,GFLO_DRAINED_CHECKPOINT='1')).returncode
    finally:
        waited = time.monotonic() - start
        _log(dict(me, **{'from': wall, 'to': round(wall + waited, 3)}))
    if code == 75:
        waited += _rejoin()
        if strict and _lost:
            raise RuntimeError("GPU lease rejoin failed")
    elif strict and code != 0:
        raise RuntimeError("GPU checkpoint failed")
    if waited < NOTICEABLE_S:
        return 0.0
    _paused += waited
    return waited


def _alive(pid, pstart=None):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return pstart is None or _proc_start(pid) == pstart


def _pause_record(line):
    """An invalid close must not overwrite a valid span with the same key."""
    import math
    try:
        row = json.loads(line.decode('utf-8'))
        if not isinstance(row, dict):
            return None
        if 'pid' in row and (type(row['pid']) is not int or not 0 < row['pid'] < 2**31):
            return None
        for stamp in (row.get('from'), row.get('to', 0)):
            if type(stamp) not in (int, float) or not math.isfinite(stamp):
                return None
        if 'to' in row and row['to'] < row['from']:
            return None
        return row
    except (ValueError, OverflowError, RecursionError):
        return None


def paused_between(start, end, lid=None):
    """Seconds this lease spent paused within the wall-clock window [start, end] (any process of the job). A pause
    still in progress counts up to now; overlapping pauses of sibling processes count once."""
    lid = lid or os.environ.get('GPU_LEASE_ID')
    if not lid:
        return 0.0
    try:
        lines = (lease_dir() / 'pauses.jsonl').read_bytes().splitlines()
    except OSError:
        return 0.0
    spans = {}
    for line in lines:
        pause = _pause_record(line)
        if pause and pause.get('lease') == lid:
            key = (pause.get('pid'), pause['from'])
            if 'to' in pause or key not in spans:
                spans[key] = (pause.get('to'), pause.get('pstart'))
    now, intervals = time.time(), []
    for (pid, begin), (finish, pstart) in spans.items():
        if finish is None:  # open: still waiting if its process lives (same start time), else cut off: count nothing
            if pid is None or not _alive(pid, pstart):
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


def step_aside():
    """Before CPU-only work (test runs, setup): mark the lease idle (unit 28f), so a stricter request arriving while the
    work runs takes the GPU at once; the job keeps working, and its next safe point clears the mark or waits for the turn."""
    global _lost
    lid = os.environ.get('GPU_LEASE_ID')
    if not lid or _lost or not os.access(lease_bin(), os.X_OK):
        return  # (marked even when nobody waits now: a request may arrive while the CPU work runs)
    if subprocess.run([lease_bin(), 'checkpoint', '--no-wait'], check=False).returncode == 75:
        _rejoin()
