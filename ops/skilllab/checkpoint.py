"""Skills-lab checkpoint (unit 31): problems the owner should hear about while experiments run unattended, as JSON
lines {key, text}. steward.sh runs it on the rig every 15 min and pings the phone once per new problem, again every
12 h while it lasts, and once when all clear. A void task (no model answer three times) has its own alert
(state/health-alert); this covers the rest:
  failing     a cell active in the last day with over a quarter of its runs unscored for a reason other than the
              GPU queue (setup or verifier errors, agent crashes), or 3+ such runs;
  stalled     a cell a runner is working on (a running cell.sh) whose log has not moved for STALL_H hours;
  no-progress cells running but no task finished anywhere for IDLE_H hours (a stuck lease, a hung trial);
  planner     "plan failed" / "failed" lines in runner.log within the last 2 h;
  disk        under DISK_GB free on the rig;
  screen      a no-skill screen chain stopped without queuing its skill experiment."""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import view  # noqa: E402

STALL_H, IDLE_H, DISK_GB = 4, 8, 60
GPU_QUEUE = 'timed out waiting for the GPU'


def running_cells():
    """The --out of every cell.sh process now running on this host."""
    out = subprocess.run(['ps', '-eo', 'args'], capture_output=True, text=True).stdout
    return [m.group(1) for m in re.finditer(r'cell\.sh .*?--out (\S+)', out)]


def problems(lab_dir=None, running=None, free_gb=None, now=None):
    lab = Path(lab_dir or view.LAB)
    now = now or time.time()
    running = [str(Path(p)) for p in (running_cells() if running is None else running)]
    free_gb = shutil.disk_usage(lab).free / 2**30 if free_gb is None else free_gb
    found = []
    newest_done = 0.0
    for c in view.cells(lab):
        d = lab / 'runs' / c['cell']
        log = d / 'harbor.log'
        # a cell that has just started has no log yet: count from its cell.json (2026-12-15: "499258 h")
        changed = log.stat().st_mtime if log.exists() else (d / 'cell.json').stat().st_mtime
        if (d / 'done').is_dir():
            newest_done = max([newest_done] + [p.stat().st_mtime for p in (d / 'done').iterdir()])
        if str(d) in running and now - changed > STALL_H * 3600:
            found.append({'key': f'stalled:{c["cell"]}',
                          'text': f'{c["cell"]}: no log progress for {(now - changed) / 3600:.0f} h'})
        if now - changed > 24 * 3600:
            continue
        rows = c['rows']
        # Model calls the server refused or broke off (not 200; 499 = the client left while it waited). Parallel trials
        # share the model's 4 slots and one 262144-token KV pool (2026-12-15): a full pool would show here first.
        calls = []
        try:
            with (d / 'calls.jsonl').open() as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if 'status' in entry and entry.get('ts', 0) > now - 6 * 3600:
                        calls.append(entry['status'])
        except OSError:
            pass
        failed = sum(1 for st in calls if st not in (200, 499))
        if len(calls) >= 20 and failed / len(calls) > 0.02:
            found.append({'key': f'calls:{c["cell"]}', 'text': f'{c["cell"]}: {failed} of {len(calls)} model calls in 6 h '
                                                              f'failed at the server (slots or KV pool full? see relay.log)'})
        cut = sum(1 for r in rows if r.get('ended_on_cut'))
        if len(rows) >= 6 and cut / len(rows) > 0.1:
            found.append({'key': f'cut:{c["cell"]}', 'text': f'{c["cell"]}: {cut} of {len(rows)} runs ended on a reply cut at '
                                                            f'the output limit (check the context and reply cap given to Pi)'})
        bad = [r for r in rows if r.get('score') is None and r.get('exception') not in (GPU_QUEUE, 'no model answer')]
        if rows and (len(bad) >= 3 or len(bad) / len(rows) > 0.25):
            kinds = sorted({str(r.get('exception') or 'no reward') for r in bad})
            found.append({'key': f'failing:{c["cell"]}',
                          'text': f'{c["cell"]}: {len(bad)} of {len(rows)} runs unscored ({", ".join(kinds)[:120]})'})
    if running and newest_done and now - newest_done > IDLE_H * 3600:
        found.append({'key': 'no-progress', 'text': f'no task finished for {(now - newest_done) / 3600:.0f} h '
                                                     f'while {len(running)} cell(s) run; check the GPU line'})
    log = lab / 'runner.log'
    if log.exists():
        recent = []
        retries = {}
        for line in log.read_text(errors='replace').splitlines()[-400:]:
            try:
                at = time.mktime(time.strptime(line[:19], '%Y-%m-%d %H:%M:%S'))
            except ValueError:
                continue
            if now - at < 2 * 3600 and re.search(r'\bfailed\b', line):
                recent.append(line[20:].strip())
            if now - at < 2 * 3600:
                lane = 'build' if line[20:].startswith('[build]') else 'main'
                if 'runner start (' in line or 'cell completed' in line:
                    retries.pop(lane, None)
                elif 'snapshot conflict' in line or 'cell stopped' in line or 'missing or invalid cell snapshot' in line:
                    retries[lane] = retries.get(lane, 0) + 1
        for lane, count in retries.items():
            if count >= 2:
                found.append(dict(key=f'retry:{lane}', text=f'{lane}: {count} unsuccessful starts or stops in 2 h. Check runner.log and frozen inputs.'))
        if recent:
            found.append({'key': 'planner', 'text': f'runner: {len(recent)} failure line(s) in 2 h, last: {recent[-1][:150]}'})
    if free_gb < DISK_GB:
        found.append({'key': 'disk', 'text': f'rig disk: {free_gb:.0f} GB free'})
    for path in sorted((lab / 'experiments').glob('*.json')):
        x = view.read_json(path, {})
        r = x.get('screen_result') or {}
        if r.get('stopped'):
            found.append({'key': f'screen:{x.get("name")}', 'text': f'{x.get("name")}: screen chain stopped: {r["stopped"]} '
                                                                    f'({r.get("headroom")} headroom tasks)'})
    return found


if __name__ == '__main__':
    for p in problems():
        print(json.dumps(p))
