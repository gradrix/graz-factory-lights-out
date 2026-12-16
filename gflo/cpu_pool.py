"""Placement of disposable, replayable CPU work. No model or release authority."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import socket
import statistics
import time
import zlib

ROOT = Path.home() / 'factory' / 'cpu-pool'
KINDS = ('python', 'index', 'comparison')
HOSTS = ('rig', 'acer', 'azure-vm')
LIMIT = 32 * 1024 * 1024


def unpack(data):
    stream = zlib.decompressobj()
    raw = stream.decompress(data, LIMIT + 1)
    if len(raw) > LIMIT or not stream.eof or stream.unused_data:
        raise ValueError('invalid CPU packet')
    return json.loads(raw)


def pack(value):
    raw = json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode()
    if len(raw) > LIMIT:
        raise ValueError('oversize CPU packet')
    return zlib.compress(raw, 1)


def exchange(path, packet):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(20)
        conn.connect(str(path))
        conn.sendall(len(packet).to_bytes(4, 'big') + packet)
        with conn.makefile('rb') as source:
            size = int.from_bytes(source.read(4), 'big')
            if not 0 < size <= LIMIT:
                raise ValueError('worker disconnected')
            return unpack(source.read(size))


def cost(kind, host, size, state, history, busy):
    """Estimate wall time from completed samples, incremental transfer and contention."""
    samples = [r for r in history if r['kind'] == kind and r['host'] == host and r['ok']
               and (kind == 'python' or max(size, 256)/4 <= r['size'] <= max(size, 256)*4)][-15:]
    base = (0.32 if kind == 'python' else 0.06 + size/900000)
    rate = {'rig': float('inf'), 'acer': 25e6, 'azure-vm': 3e6}[host]
    if samples:
        base = statistics.median(max(.01, r['seconds'] - r['size']/rate) for r in samples)
    pressure = max(0, (state['load']+busy)/state['cores'] - .7)
    return base * (1 + pressure * 2 + busy / state['slots']) + size/rate + (
        0 if samples or host == 'rig' else .45 if host == 'acer' else 1.2)


def options(root, kind, now):
    cfg = json.loads((root/'nodes.json').read_text())
    result = {}
    for host in HOSTS:
        if host not in cfg or kind not in cfg[host]['kinds']:
            continue
        row = dict(cfg[host])
        if host == 'rig':
            row.update(load=os.getloadavg()[0], cores=os.cpu_count() or 1)
        else:
            try:
                status = json.loads((root/(host+'.json')).read_text())
            except (OSError, ValueError):
                continue
            if (not 0 <= now-status['at'] < 60 or status['free_mb'] < 1600
                    or not (root/(host+'.sock')).is_socket()):
                continue
            row.update(load=status['load'], cores=status['cores'])
        result[host] = row
    return result


@contextlib.contextmanager
def reserve(root, kind, size):
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    with contextlib.ExitStack() as stack:
        with (root/'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            history = recent(root)
            ranks = []
            now = time.time()
            for host, state in options(root, kind, now).items():
                last = next((r for r in reversed(history) if r['host'] == host and r['kind'] == kind), None)
                if last and not last['ok'] and now-last['at'] < 60:
                    continue
                busy = 0
                free = None
                for i in range(state['slots']):
                    slot = stack.enter_context((root/f'{host}.{i}.slot').open('a'))
                    try:
                        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        if free is None:
                            free = slot
                        else:
                            slot.close()
                    except BlockingIOError:
                        busy += 1
                if free:
                    ranks.append((cost(kind, host, size, state, history, busy), host, busy, free))
            ranks.sort()
            for row in ranks[1:]:
                row[3].close()
        yield ranks[0][:3] if ranks else (None, 'rig', 0)


def recent(root):
    path = root/'history.jsonl'
    if not path.exists():
        return []
    with path.open('rb') as source:
        source.seek(max(0, path.stat().st_size - 65536))
        rows = []
        for line in source:
            try:
                rows.append(json.loads(line))
            except (ValueError, UnicodeError):
                continue
    return rows[-200:]


def record(root, **row):
    with contextlib.suppress(OSError):
        with (root/'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = root/'history.jsonl'
            if path.exists() and path.stat().st_size > 1048576:
                path.replace(root/'previous.jsonl')
            with path.open('a') as log:
                print(json.dumps(dict(at=time.time(), **row)), file=log)


def dispatch(kind, payload, local, decode, root=None):
    """Retry transport errors locally once. A failed computation is still a valid result."""
    root = root or ROOT
    if kind not in KINDS or not (root/'nodes.json').is_file():
        return local()
    stack = contextlib.ExitStack()
    try:
        packet = pack(dict(kind=kind, **payload))
        predicted, host, busy = stack.enter_context(reserve(root, kind, len(packet)))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        stack.close()
        return local()
    with stack:
        start = time.monotonic()
        ok = False
        try:
            if host == 'rig':
                value = local()
            else:
                value = decode(exchange(root/(host+'.sock'), packet))
            ok = True
            return value
        except (OSError, ValueError, KeyError, TypeError, AttributeError, zlib.error):
            if host == 'rig':
                raise
        finally:
            record(root, kind=kind, host=host, busy=busy, size=len(packet), predicted=predicted,
                   seconds=round(time.monotonic()-start, 4), ok=ok)
    return local()
