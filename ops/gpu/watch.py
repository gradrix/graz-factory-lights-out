"""One observation of a Linux GPU queue. No model calls, no authority to revoke leases."""
import json
import os
from pathlib import Path
import time

import lease


def readings(path, wall):
    try:
        if not 0 <= wall - path.stat().st_mtime <= 90:
            return {}
        values = {}
        for line in path.read_text().splitlines():
            if line.startswith(('gflo_llm_n_decode_total', 'gflo_llm_prompt_tokens_total',
                                'gflo_llm_tokens_predicted_total', 'gflo_gpu{field="utilization_percent"}')):
                key, value = line.rsplit(None, 1)
                values[key] = float(value)
        return values
    except (OSError, ValueError):
        return {}


def observe(state, previous, metrics, now, wall, boot, slice_s=1200, lend_after=lease.DEFAULT_LEND_AFTER):
    holder = state['holder'] or {}
    queue = sorted(state['waiting'], key=lambda e: bool(e.get('idle')))
    ready = [e for e in queue if not e.get('idle')]
    same_boot = previous.get('boot') == boot and 0 <= now - previous.get('tick', -1000) <= 90
    if not same_boot:
        previous = {}
    counters = {k: v for k, v in metrics.items() if k.startswith('gflo_llm_')}
    util = metrics.get('gflo_gpu{field="utilization_percent"}')
    active = counters != previous.get('counters', {}) or (util is not None and util >= 10)
    owner = holder.get('id')
    phase = 'free' if not holder else 'idle' if holder.get('idle') else 'borrowed' if holder.get('loan') else 'held'
    if util is None:
        phase = 'unknown'
    quiet = bool(ready and not active and util is not None)
    if quiet and previous.get('quiet') and previous.get('owner') == owner and previous.get('phase') == phase:
        since = previous.get('since', now)
    else:
        since = now
    seconds = int(now - since)
    alarm = ''
    if util is None:
        alarm = 'GPU metrics missing or stale'
    elif seconds >= 300:
        alarm = 'Runnable work waiting with no observed GPU activity for five minutes'
    rows = []
    for entry, label in ([(holder, phase)] if holder else []) + [
            (e, 'parked' if e.get('idle') else 'queued') for e in queue]:
        start = entry.get('phase_since', entry.get("idle") or (entry["ts"] if label == "queued" else entry.get("granted", entry["ts"])))
        row = dict(name=entry['name'], cls=entry['cls'], phase=label, age=max(0, int(now - start)))
        if entry.get('aged'):
            row['aged'] = True
        rows.append(row)
    # batch work (skills lab, replays) waits behind stricter and equal jobs by design: warn only after 3 h; image and
    # factory work should never wait 30 min (2026-12-15: eight pings a night for lab cells taking turns)
    if any(r["phase"] == "queued" and r["cls"] != 'batch' and r["age"] >= 1800 for r in rows):
        alarm = 'Runnable job waiting at least 30 minutes' + ('. ' + alarm if alarm else '')
    elif any(r["phase"] == "queued" and r["age"] >= 3 * 3600 for r in rows):
        alarm = 'Runnable batch job waiting at least 3 hours' + ('. ' + alarm if alarm else '')
    sample = dict(at=int(wall), name=holder.get('name', 'Free'), util=util, waiting=len(ready),
                  quiet=quiet, phase=phase)
    history = previous.get('history', [])[-119:] + [sample]
    delay = None
    if ready and holder and not holder.get("nested") and "granted" in holder:
        delay = lease.handoff_delay(holder, ready, now, slice_s)
        if (lend_after and holder.get("idle") and holder.get("kind") == "llm"
                and ready[0].get("kind") == "llm"
                and ready[0].get("asked", float("-inf")) >= now - lease.ASKED_WITHIN_S):
            loan = max(0, holder["idle"] + lend_after - now)
            delay = min(delay, loan) if delay is not None else loan
    return dict(at=int(wall), quiet=quiet, boot=boot, tick=now, owner=owner, phase=phase, since=since, seconds=seconds,
                handoff_s=delay, alarm=alarm, rows=rows, counters=counters, history=history)


def main():
    root = Path(os.environ.get('GPU_LEASE_DIR') or Path.home() / '.local/state/gpu-lease')
    gpu = lease.Gpu(root)
    state = gpu.status()
    target = root / 'health.json'
    try:
        previous = json.loads(target.read_text())
    except (OSError, ValueError):
        previous = {}
    wall = time.time()
    path = Path(os.environ.get('GFLO_METRICS_OUT', '/var/lib/prometheus/node-exporter/gflo.prom'))
    report = observe(state, previous, readings(path, wall), lease.boot_clock(), wall, lease.boot_id(), gpu.slice_s, gpu.lend_after)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(report))
    tmp.replace(target)
    print(report['alarm'])


if __name__ == '__main__':
    main()
