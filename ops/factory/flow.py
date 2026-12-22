"""Factory flow view (unit 30 slice A, owner 2026-12-13: "see how each feature/fix/question goes, the flow, duration
and where it goes; also infra and services"). The dashboard reads rig state. Only reviewed conversations can write to Forgejo.

    flow.py serve [--bind 100.64.0.5] [--port 18210]    the page at /, the data at /api.json, /health
    flow.py json                                         the data once, to stdout

Per request (an issue), newest first: each build run as a timeline of the engine's stages (intent, plan, steps, final
check, repairs) with the steps of every queue round, their attempts and the time their worker spent working and waiting
for the GPU; the outcome, the final check's verdict and unmet points, the repairs' diagnoses, deploy, self-heal and the
loop's own log for the issue. Beside it the rig: GPU, model router, disk, who holds the GPU lease and who waits, the
services and the benchmark queue. The dashboard exposes aggregate role usage. Forgejo credentials stay request-scoped. Bound to the mesh address only: issue titles of private repositories are shown.
"""
import argparse
from datetime import datetime
from zoneinfo import ZoneInfo
import fcntl
import hashlib
import sys
import sqlite3
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from submissions import submit, Unconfirmed
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ops.skilllab import projection

HOME = Path.home()
FACTORY = Path(os.environ.get('GFLO_FLOW_FACTORY', HOME / 'factory'))
APPS = Path(os.environ.get('GFLO_FLOW_APPS', HOME / 'gflo-apps'))
QUEUE = Path(os.environ.get('GFLO_FLOW_QUEUE', HOME / 'rolebench' / 'queue'))
LEASE = Path(os.environ.get('GFLO_FLOW_LEASE', HOME / '.local' / 'state' / 'gpu-lease'))
PROM = Path(os.environ.get('GFLO_FLOW_PROM', '/var/lib/prometheus/node-exporter/gflo.prom'))
FORGE = 'https://git.ts.vpn.lmgx.site'
DAYS = 3


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def jsonl(path, tail=None):
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-tail:] if tail else lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


_MODEL = {}


KNOWN_TOOLS = {'project_probe','symbols','read','write','edit','check','lines','search','python','docs','request_context',
               'run','map','question','finish','list','patch'}


def model_use(trajectory):
    """Extract counters only. Never copy raw arguments, prompts or results to the browser."""
    stamp = mtime(trajectory)
    cached = _MODEL.get(trajectory)
    if cached and cached[0] == stamp:
        return cached[1]
    use = dict(turns=0,model_s=0.0,generated=0,generate_s=0.0,prompt=0,prompt_s=0.0,
               tools=[],container=False,pending=False,untimed=False,missing=0)
    try:
        with open(trajectory) as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                kind = event.get('event')
                if kind == 'container':
                    use['container'] = True
                elif kind == 'request':
                    use['pending'] = True
                elif kind == 'tool':
                    name = (event.get('call') or {}).get('name')
                    res = event.get('result')
                    failed = isinstance(res,dict) and bool(res.get('error') or res.get('exit_code')
                             or res.get('passed') is False or res.get('timed_out'))
                    tool = dict(name=name if name in KNOWN_TOOLS else 'other', turn=use['turns'],failed=failed)
                    if name == 'project_probe' and isinstance(res, dict):
                        if res.get('decision') in ('granted','denied'):
                            tool['decision'] = res['decision']
                        if res.get('runtime') in ('project','node','python'):
                            tool['runtime'] = res['runtime']
                    if isinstance(event.get('active_s'),(int,float)):
                        tool['seconds'] = event['active_s']
                    use['tools'].append(tool)
                elif kind == 'response':
                    use['pending'] = False
                    use['turns'] += 1
                    body = event.get('body') or {}
                    timings = body.get('timings') or {}
                    usage = body.get('usage') or {}
                    use['missing'] += int(not timings and not usage)
                    if not timings and isinstance(event.get('active_s'),(int,float)):
                        use['model_s'] += event['active_s']
                    else:
                        use['untimed'] |= not bool(timings)
                    use['generated'] += usage.get('completion_tokens',timings.get('predicted_n',0))
                    use['prompt'] += usage.get('prompt_tokens',timings.get('prompt_n',0))
                    use['generate_s'] += timings.get('predicted_ms',0) / 1000
                    use['prompt_s'] += timings.get('prompt_ms',0) / 1000
    except (OSError,ValueError,TypeError,AttributeError):
        use['missing'] += 1
    use['model_s'] += use['generate_s'] + use['prompt_s']
    if len(_MODEL) >= 2000:
        _MODEL.clear()
    _MODEL[trajectory] = stamp,use
    return use


def step_metrics(state):
    """Where a step's time went, attempt by attempt: model, tools (worker time beyond the model), GPU waits, checks
    and review (worker end to verification), and the tokens the model read and wrote."""
    total = {'traces': [], 'untimed': False, 'attempts': 0, 'model_s': 0.0, 'tool_s': 0.0, 'gpu_wait_s': 0.0, 'check_s': 0.0, 'turns': 0,
             'generated': 0, 'generate_s': 0.0, 'prompt': 0, 'prompt_s': 0.0, 'first': None, 'last': None}
    for attempt in sorted(Path(state).glob('attempts/*'), key=lambda p: int(p.name) if p.name.isdigit() else 0):
        began, worked, checked = mtime(attempt / 'input.json'), mtime(attempt / 'worker.json'), mtime(attempt / 'verification.json')
        if not began:
            continue
        worker = read_json(attempt / 'worker.json', {}) or {}
        use = model_use(attempt / 'trajectory.jsonl')
        paused = float(worker.get('paused_s') or 0)
        verdict = read_json(attempt / 'verification.json', {}) or {}
        total['traces'].append(dict(use, number=attempt.name,start=began,end=checked or worked,
                                    wait=worker.get('paused_s'),elapsed=worker.get('elapsed_s'),
                                    passed=verdict.get('passed'),worked=bool(worked)))
        total['untimed'] |= use['untimed']
        total['attempts'] += 1
        total['first'] = total['first'] or began
        total['last'] = checked or worked or mtime(attempt/'trajectory.jsonl') or began
        for key in ('turns', 'generated', 'generate_s', 'prompt', 'prompt_s', 'model_s'):
            total[key] += use[key]
        total['gpu_wait_s'] += paused
        if worked:
            total['tool_s'] += max(0.0, worked - began - paused - use['model_s'])
        if worked and checked:
            total['check_s'] += max(0.0, checked - worked)
    return total


def queue_rounds(engine, producers=None, stage=0):
    """Every change-queue round of a run, in order: its steps with status, attempts, times and where the time went."""
    rounds = []
    producers = {} if producers is None else producers
    history = (read_json(engine/'record.json',{}) or {}).get('rounds',[])
    repairs = {r['queue']:r.get('after',{}).get('atom') for r in history if r.get('queue')}
    def round_number(path):
        match = re.fullmatch(r'queue-r(\d+)-spec.json', path.name)
        return int(match[1]) if match else 0
    for spec_path in sorted(engine.glob('queue*-spec.json'), key=round_number):
        name = spec_path.name.removesuffix('-spec.json')
        spec = read_json(spec_path, {}) or {}
        queue = read_json(engine / name / 'queue.json', {}) or {}
        done = queue.get('done') or {}
        steps, previous = [], mtime(spec_path)
        for step in spec.get('steps') or []:
            sid = step.get('id', '?')
            folder = engine / name / 'steps' / sid
            result = done.get(sid) or {}
            timing = (queue.get('overlap') or {}).get(sid) or {}
            overlap = timing.get('status')
            verified = timing.get('verified_at')
            launched = timing.get('started_at')
            lead = (round(max(0, verified - launched), 2)
                    if isinstance(verified, (float,int)) and isinstance(launched, (float,int)) else None)
            if not result and not folder.exists() and steps and spec.get('overlap'):
                for task in (engine/name).glob(f'ahead-*/{len(steps)-1}/task/task.json'):
                    if ((read_json(task,{}) or {}).get('atom') or {}).get('id') == sid:
                        folder = task.parent
                        overlap = 'speculative'
                        break
            run = result.get('run')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', str(run or '')):
                run = None
            if not run and not result and (folder / 'task.json').exists():  # running: the queue records its run when it ends
                run = next((p.parents[2].name for p in sorted((engine.parent / 'state').glob('*/attempts/1/input.json'),
                                                                     key=mtime) if (mtime(p) or 0) >= (mtime(folder / 'task.json') or 0)
                                                                     and ((read_json(p.parents[2]/'task.json',{}) or {}).get('atom') or {}).get('id')==sid), None)
            metrics = step_metrics(engine.parent / 'state' / run) if run else step_metrics(Path('/nonexistent'))
            start = metrics['first'] or mtime(folder / 'task.json')
            end = (verified or mtime(folder / 'run.log')) if result else None
            setup = max(0.0, (metrics['first'] or 0) - (previous or 0)) if metrics['first'] and previous else 0.0
            if end:
                previous = end
            ended = (engine / name / 'queue.json').exists()  # a finished round's unbuilt steps were not reached
            atom = step.get('atom') or {}
            ref = f'{stage}/{name}/{sid}'
            incoming = sorted({producers[p] for p in atom.get('files',[])+atom.get('read',[]) if p in producers})
            if result.get('status')=='accepted' and result.get('commit'):
                for path in atom.get('files',[]):
                    producers[path] = ref
            steps.append({'id': sid, 'ref':ref,'overlap':overlap,'launch_lead_s':lead,'incoming':incoming, 'traces':metrics['traces'], 'untimed':metrics['untimed'],
                          'parents':[p['id'] for p in (atom.get('handoff') or {}).get('upstream',[])],
                          'writes':len(atom.get('files',[])), 'reads':len(atom.get('read',[])), 'objective': (step.get('objective') or '')[:600], 'objective_cut':len(step.get('objective') or '')>600,
                          'status': result.get('status') or ('running' if start else 'not reached' if ended else 'waiting'),
                          'updated': end or metrics['last'] or start,
                          'attempts': result.get('attempts') or metrics['attempts'] or None,
                          'detail': (result.get('detail') or '')[:400],
                          'acceptance': (result.get('acceptance') or '')[:200], 'start': start, 'end': end,
                          'work_s': round(metrics['model_s'] + metrics['tool_s']), 'gpu_wait_s': round(metrics['gpu_wait_s']),
                          'model_s': round(metrics['model_s']), 'tool_s': round(metrics['tool_s']),
                          'check_s': round(metrics['check_s']), 'setup_s': round(setup), 'turns': metrics['turns'],
                          'generated': metrics['generated'], 'prompt': metrics['prompt'],
                          'generate_tps': round(metrics['generated'] / metrics['generate_s']) if metrics['generate_s'] else None})
        rounds.append({'name': name, 'repair_of':repairs.get(name), 'steps': steps})
    return rounds


def run_totals(rounds):
    """A run's time by kind and the model's speed, summed over its steps."""
    steps = [s for r in rounds for s in r['steps']]
    total = {k: sum(s.get(k) or 0 for s in steps) for k in ('model_s', 'tool_s', 'gpu_wait_s', 'check_s', 'setup_s',
                                                             'turns', 'generated', 'prompt')}
    total['untimed'] = any(s.get('untimed') for s in steps)
    total['attempts'] = sum(s.get('attempts') or 0 for s in steps)
    total['accepted'] = sum(s['status'] == 'accepted' for s in steps)
    generate = sum((s['generated'] / s['generate_tps']) for s in steps if s.get('generate_tps'))
    total['generate_tps'] = round(total['generated'] / generate) if generate else None
    return total


def stages(events, start, end, finished):
    """The engine's stages as spans: each event marks a stage as it finished (ops/factory/engine.py Record), so a stage
    runs from the previous event to its own; after the last one the run is still working (unless it ended)."""
    marks = [(e['at'], e.get('stage', '?')) for e in events if isinstance(e.get('at'), (int, float))]
    spans, previous = [], start
    for at, stage in marks:
        if at - previous >= 1 or stage in COLORS:
            spans.append({'stage': stage, 'start': previous, 'end': at})
        previous = at
    if not finished and end - previous >= 1:
        spans.append({'stage': 'working', 'start': previous, 'end': end, 'color': '#0284c7'})
    return [s for s in spans if s['end'] - s['start'] >= 1]


LOOP_LABELS = {'progressive': ('Pi first attempt', '#0284c7'),
               'intent': ('master plans', '#8b5cf6'), 'revision': ('master revises', '#ef4444'),
               'rounds': ('atoms (local coder)', '#0ea5e9')}


def loop_labels(spans, record):
    """An atom-loop run's spans named for what ran in them (ops/factory/loop.py): its plan is saved with the intent, so
    the span before it is the master planning, not "understand"; a revision event ends the master's replanning."""
    if record.get('loop') != 'atoms':
        return spans
    return [dict(s, label=LOOP_LABELS[s['stage']][0], color=LOOP_LABELS[s['stage']][1]) if s['stage'] in LOOP_LABELS else s
            for s in spans]


def role_usage(folder):
    """Only share aggregate model identities and costs. Do not mix retries across builds."""
    key = f'{folder.parent.name}/{folder.name}'
    totals = {}
    for path in folder.parent.glob('request-budget*.json'):
        if path.is_symlink():
            continue
        ledger = read_json(path, {}) or {}
        attempts = {a.removesuffix('/explore') for a in ledger.get('attempts', {})}
        for call in ledger.get('calls', []):
            attempt = call.get('attempt')
            if attempt is None:
                if attempts != {key}:
                    continue
            elif attempt not in (key, key+'/explore'):
                continue
            model = str(call.get('model') or 'unknown')[:80]
            role = call.get('role') or 'unattributed'
            row = totals.setdefault((model, role), dict(model=model, role=role, calls=0,
                                    hosted=model.startswith('codex:'), tokens=0, missing=0, errors=0))
            row['calls'] += 1
            row['errors'] += int(call.get('status') == 'error')
            usage = call.get('usage') or {}
            tokens = usage.get('total_tokens')
            if tokens is None and all(type(usage.get(k)) is int for k in ('input_tokens','output_tokens')):
                tokens = usage['input_tokens'] + usage['output_tokens']
            if isinstance(tokens, int):
                row['tokens'] += tokens
            else:
                row['missing'] += 1
    return list(totals.values())


def worker_runtimes(folder):
    """Report observed workers, including mixed or resumed runs, without exposing configuration."""
    workers = set()
    for path in folder.glob('state/*/attempts/*/trajectory.jsonl'):
        try:
            with path.open() as lines:
                first = json.loads(next(lines))
                if first.get('event') != 'start':
                    continue
                worker = first.get('config', {}).get('worker', 'gflo')
                if worker == 'pi':
                    events = [json.loads(line) for _, line in zip(range(2), lines)]
                    worker = 'Pi · Docker' if any(e.get('event') == 'container' for e in events) else 'Pi'
                if worker in ('Pi', 'Pi · Docker', 'gflo', 'scoped', 'mini-swe-agent', 'codex'):
                    workers.add(worker)
        except (OSError, ValueError, StopIteration):
            continue
    return sorted(workers)


def direct_view(record):
    info = record.get('progressive')
    if not isinstance(info, dict) or info.get('status') not in ('trying', 'submitted', 'escalated'):
        return None
    counts = {k: info[k] if type(info.get(k)) is int else 0 for k in ('commands', 'checks')}
    return dict(counts, status=info['status'])


def activity(engine, rounds):
    return max([mtime(engine/'record.json') or 0, mtime(engine/'request-budget.json') or 0] +
               [s.get('updated') or 0 for r in rounds for s in r['steps']])


def gpu_state(record, directory, state, pid=None):
    lid = record.get('gpu_lease') or read_json(directory/'gpu-lease.json')
    holder = state.get('holder') or {}
    def matches(entry):
        return bool(lid and entry.get('id') == lid) or bool(pid and entry.get('pid') == pid)
    for job in state.get('waiting') or []:
        if matches(job) and not job.get('idle'):
            since = job.get('phase_since')
            elapsed = max(0,int(time.clock_gettime(time.CLOCK_BOOTTIME)-since)) if isinstance(since,(int,float)) else None
            return dict(waiting=True, seconds=elapsed, holder=holder.get('name'))
    if matches(holder):
        return dict(waiting=False, lending=holder.get('idle') is not None)


def lifecycle(phase, finished, updated, now, gpu, alive=False, deploy=None):
    """Terminal receipts outrank lingering processes. Parked CPU work is not a GPU waiter."""
    stale = not finished and not (alive or gpu) and now-updated > 300
    if finished:
        gpu = None
        if deploy:
            phase = {'live':'deployed','failed':'deploy_failed','reverted':'rolled_back'}.get(deploy,deploy)
    elif gpu and gpu['waiting']:
        phase = 'waiting_gpu'
    elif stale and phase not in ('reconciling','publishing'):
        phase = 'interrupted'
    elif gpu and gpu.get('lending'):
        phase = 'cpu_work'
    action = {'reconciling':'Check the remote branch and open pull request before resuming.',
              'publishing':'Verify the published branch before resuming.',
              'interrupted':'Inspect the last checkpoint and worker before resuming.',
              'deploy_failed':'Review deployment diagnostics before retrying.',
              'awaiting_review':'Review the pull request.',
              'waiting_gpu':'Waiting for the next scheduler handoff.'}.get(phase)
    return dict(gpu=gpu,lifecycle=phase or 'starting',active=not finished and not stale,stale=stale,next_action=action)


def outcomes(requests):
    groups = {}
    totals = dict(runs=0,unmatched=0,verified=0,first_verified=0,deployed=0,rollbacks=0,
                  missing_cost=0,tokens=0,wait_s=0,model_s=0,check_s=0,interrupted=0,resumes=0)
    for request in requests:
        for run in sorted(request['runs'],key=lambda r:r['start']):
            totals['runs'] += 1
            if run['intent_key']:
                groups.setdefault((request['issue'],run['intent_key']),[]).append(run)
            else:
                totals['unmatched'] += 1
            totals['missing_cost'] += int(not run['usage'] or any(r['missing'] for r in run['usage']))
            totals['tokens'] += sum(r['tokens'] for r in run['usage'])
            totals['wait_s'] += run['totals']['gpu_wait_s']
            for field in ('model_s','check_s'):
                totals[field] += run['totals'][field]
            totals['interrupted'] += int(run['stale'])
            totals['resumes'] += int(run['resumes']) if str(run['resumes']).isdigit() else 0
            totals['rollbacks'] += int(run['lifecycle']=='rolled_back')
    first_seconds = []
    for runs in groups.values():
        verified = next((r for r in runs if r['verified']),None)
        if verified:
            first_seconds.append(max(0,verified['end']-runs[0]['start']))
        totals['first_verified'] += int(runs[0]['verified'])
        totals['verified'] += int(any(r['verified'] for r in runs))
        totals['deployed'] += int(any(r['lifecycle']=='deployed' for r in runs))
    return dict(totals,intents=len(groups),
                mean_to_verified_s=sum(first_seconds)/len(first_seconds) if first_seconds else None,
                tokens_per_verified=round(totals['tokens']/totals['verified']) if totals['verified']
                and not totals['missing_cost'] and not totals['unmatched'] else None)


def run_view(folder, now, state=None):
    status = read_json(folder / 'status.json', {}) or {}
    record = read_json(folder / 'engine' / 'record.json', {}) or {}
    rounds = queue_rounds(folder / 'engine')
    finished = status.get('phase') in ('done', 'failed')
    updated = max(activity(folder/'engine', rounds), mtime(folder/'status.json') or 0)
    alive = False
    pid = None
    if not finished and (folder/'pid').is_file():
        try:
            candidate = int((folder/'pid').read_text())
            args = Path(f'/proc/{candidate}/cmdline').read_bytes().split(b'\0')
            if os.fsencode(folder) in args:
                alive, pid = True, candidate
        except (ValueError, OSError):
            pass
    if state is None:
        state = read_json(LEASE/'state.json',{}) or {}
    gpu = gpu_state(record,folder/'engine',state,pid)
    start = int(folder.name)
    end = (mtime(folder / 'status.json') or now) if finished else now
    final = record.get('final') or {}
    heal = read_json(folder / 'heal' / 'heal.json')
    deploy = read_json(folder / 'deploy' / 'status.json')
    explore = read_json(folder / 'explore' / 'explore.json')
    phase = status.get('outcome') or status.get('phase')
    if phase == 'engine' and record.get('final'):
        phase = 'verifying'
    elif phase == 'engine' and rounds:
        phase = 'building'
    elif phase == 'engine':
        phase = 'planning'
    if phase == 'delivered' and status.get('pr'):
        phase = 'awaiting_review'
    request = record.get('request')
    base = status.get('base') or record.get('base')
    identity = hashlib.sha256(json.dumps([request,base]).encode()).hexdigest() if request and base else None
    verified = bool(status.get('outcome')=='delivered' and status.get('pr') and status.get('verification_version')==2)
    return {
        **lifecycle(phase,finished,updated,now,gpu,alive,(deploy or {}).get('phase')),
        'intent_key':identity,'verified':verified,
        'id': folder.name, 'workers': worker_runtimes(folder), 'usage': role_usage(folder),
        'progressive': direct_view(record), 'updated': updated,
        'integration_check': (record.get('integration_test') or {}).get('passed'), 'start': start, 'end': end, 'finished': finished,
        'phase': status.get('phase'), 'outcome': status.get('outcome'), 'error': (status.get('error') or '')[:500],
        'pr': status.get('pr'), 'code': (folder / 'code.sha').read_text().strip() if (folder / 'code.sha').exists() else None,
        'resumes': (folder / 'resumes').read_text().strip() if (folder / 'resumes').exists() else None,
        'objective': ((record.get('intent') or {}).get('objective') or '')[:800],
        'acceptance': [str(a)[:300] for a in (record.get('intent') or {}).get('acceptance') or []],
        'stages': loop_labels(stages(jsonl(folder / 'engine' / 'events.jsonl'), start, end, finished), record),
        'rounds': rounds,
        'totals': run_totals(rounds),
        'repairs': [{'kind': r.get('kind'), 'queue': r.get('queue'), 'diagnosis': (r.get('diagnosis') or '')[:700]}
                    for r in record.get('repairs') or []],
        'final': {'decision': final.get('decision'), 'summary': (final.get('summary') or '')[:700],
                  'unmet': [str(c.get('criterion', ''))[:300] for c in final.get('criteria') or [] if not c.get('met')]}
        if final else None,
        'heal': {'outcome': heal.get('outcome'), 'reason': (heal.get('reason') or '')[:400], 'title': heal.get('title')}
        if isinstance(heal, dict) else None,
        'deploy': {'phase': deploy.get('phase'), 'error': (deploy.get('error') or '')[:300]} if isinstance(deploy, dict) else None,
        'explore': {'verdict': explore.get('verdict'), 'summary': (explore.get('summary') or '')[:500],
                    'proposals': len(explore.get('proposals') or [])} if isinstance(explore, dict) else None,
    }


def requests(now, days=DAYS, state=None):
    if state is None:
        state = read_json(LEASE/'state.json',{}) or {}
    events = jsonl(FACTORY / 'loop' / 'events.jsonl', tail=4000)
    by_issue = {}
    for event in events:
        by_issue.setdefault(event.get('issue'), []).append(event)
    out = []
    for folder in sorted((FACTORY / 'changes').glob('*/')):
        runs = [r for r in folder.iterdir() if r.is_dir() and r.name.isdigit()]
        recent = [r for r in runs if (mtime(r / 'status.json') or mtime(r) or 0) > now - days * 86400]
        for old in set(runs)-set(recent):
            if (read_json(old/'status.json',{}) or {}).get('phase') not in ('done','failed'):
                if run_view(old,now,state)['active']:
                    recent.append(old)
        if not recent:
            continue
        m = re.fullmatch(r'([^-]+)-(.+)-(\d+)', folder.name)  # OWNER-REPO-N: owners have no dash, repositories may
        issue = f'{m.group(1)}/{m.group(2)}#{m.group(3)}' if m else folder.name
        latest = max(runs, key=lambda r: int(r.name))
        title = (latest / 'title.txt').read_text().strip() if (latest / 'title.txt').exists() else issue
        views = [run_view(r, now, state) for r in sorted(recent, key=lambda r: int(r.name), reverse=True)]
        out.append({'issue': issue, 'title': title[:200], 'runs': views, 'link': f'{FORGE}/{issue.replace("#", "/issues/")}',
                    'log': [{'at': e.get('at'), 'text': str(e.get('text', ''))[:300]} for e in by_issue.get(issue, [])[-40:]],
                    'active': any(v['active'] for v in views), 'updated': max(v['updated'] for v in views)})
    known = {r['issue'] for r in out}
    for issue, rows in by_issue.items():  # questions and anything else the loop handled without a build
        if issue and issue not in known and rows and rows[-1].get('at', '') >= time.strftime('%Y-%m-%d', time.localtime(now - days * 86400)):
            out.append({'issue': issue, 'title': issue, 'runs': [], 'link': f'{FORGE}/{issue.replace("#", "/issues/")}',
                        'log': [{'at': e.get('at'), 'text': str(e.get('text', ''))[:300]} for e in rows[-20:]],
                        'active': False, 'updated': 0})
    return sorted(out, key=lambda r: (not r['active'], -r['updated']))


def command(args, timeout=8):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def infra(now,state=None):
    gpu = None
    smi = shutil.which('nvidia-smi') or '/usr/lib/wsl/lib/nvidia-smi'
    line = command([smi, '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu',
                    '--format=csv,noheader,nounits']).strip().splitlines()
    if line:
        parts = [p.strip() for p in line[0].split(',')]
        if len(parts) == 5:
            gpu = {'name': parts[0], 'util': parts[1], 'mem_used': parts[2], 'mem_total': parts[3], 'temp': parts[4]}
    prom = {}
    try:
        for row in PROM.read_text().splitlines():
            if row and not row.startswith('#') and ' ' in row and '{' not in row:
                key, value = row.rsplit(' ', 1)
                prom[key] = value
    except OSError:
        pass
    disk = shutil.disk_usage('/')
    lease = state if state is not None else (read_json(LEASE / 'state.json', {}) or {})
    holder = lease.get('holder') or None
    containers = [dict(zip(('name', 'status', 'image'), row.split('\t')))
                  for row in command(['docker', 'ps', '--format', '{{.Names}}\t{{.Status}}\t{{.Image}}']).splitlines()
                  if row.startswith('gflo-')]
    services = {}
    for row in jsonl(APPS / 'services.jsonl'):
        services.setdefault(row.get('service'), {}).update(
            {k: row.get(k) for k in ('at', 'status', 'image', 'url', 'output') if row.get(k) is not None} | {'last': row.get('status')})
    bench = [line for line in (QUEUE / 'queue.log').read_text().splitlines()[-6:]] if (QUEUE / 'queue.log').exists() else []
    loop = read_json(FACTORY / 'loop' / 'round.json', {}) or {}
    return {
        'gpu': gpu, 'cpu_fallback': prom.get('gflo_router_cpu_fallback'),
        'disk': {'used_pct': round(100 * disk.used / disk.total), 'free_gb': round(disk.free / 1e9)},
        'lease': {'holder': holder and {'name': holder.get('name'), 'cls': holder.get('cls'), 'idle': holder.get('idle') is not None},
                  'waiting': [{'name': w.get('name'), 'cls': w.get('cls')} for w in lease.get('waiting') or []]},
        'containers': containers, 'services': [dict(v, name=k) for k, v in sorted(services.items()) if k],
        'bench': bench, 'loop': {'at': loop.get('at'), 'rc': loop.get('rc'), 'failed_at': loop.get('failed_at'),
                                 'interventions': loop.get('interventions') or {}},
    }


def inventory():
    path = FACTORY / 'loop/repos.txt'
    names = path.read_text().splitlines() if path.exists() else []
    registry = read_json(APPS / 'services.json', {}) or {}
    history = {}
    for row in jsonl(APPS / 'services.jsonl'):
        history.setdefault(row.get('service'), []).append(
            {key: row.get(key) for key in ('at', 'image', 'status', 'previous')})
    result = []
    # Only the public projection of the managed app registry belongs on the mesh view.
    managed = {}
    for path in (APPS / 'managed').glob('*/state.json'):
        name = path.parent.name
        row = read_json(path, {}) or {}
        if not re.fullmatch('[a-z][a-z0-9-]{0,29}', name) or not isinstance(row, dict):
            continue
        if row.get('state') == 'deleted':
            continue
        repo = 'gradrix/' + name
        card = {k: row.get(k) for k in ('visibility', 'state', 'version', 'health', 'checked',
                                        'storage', 'resources', 'expires', 'revision')}
        card['canRollback'] = bool(row.get('previous'))
        if row.get('state') == 'active':
            if row.get('visibility') in ('private', 'public'):
                zone = 'apps' if row['visibility'] == 'public' else 'ts.vpn'
                card['url'] = f'https://{name}.{zone}.lmgx.site/'
            elif row.get('visibility') == 'preview' and isinstance(row.get('port'), int):
                if row.get('expires', 0) > time.time():
                    card['url'] = f"http://100.64.0.5:{row['port']}/"
                else:
                    card.update(state='expired', health='offline')
        card['events'] = [{k: event.get(k) for k in ('at', 'action', 'version', 'visibility')}
                          for event in row.get('history', [])[-12:][::-1] if isinstance(event, dict)]
        managed[repo] = card
        names.append(repo)
    for repo in sorted(set(names)):
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo) or '..' in repo:
            continue
        name = repo.split('/')[1]
        service = 'control' if name == 'control-plane' else name
        deployed = service in registry and repo.startswith('gradrix/')
        result.append(dict(repo=repo, experiment=name.startswith('u29-eval-'),
                           managed=managed.get(repo),
                           service=service if deployed else None,
                           history=history.get(service, [])[-12:][::-1] if deployed else []))
    return result


def projects(now=None,state=None):
    """Only share queue metadata, never the oracle or private input."""
    now = now or time.time()
    if state is None:
        state = read_json(LEASE/'state.json',{}) or {}
    rows = []
    folders = sorted((FACTORY/'projects').glob('*/record.json'),key=lambda p:mtime(p) or 0,reverse=True)
    trials = sorted(FACTORY.glob('*/engine/record.json'),key=lambda p:mtime(p) or 0,reverse=True)
    recent = set(folders[:12] + trials[:12])
    for path in folders + trials:
        trial = path in trials
        root = path.parent.parent if trial else path.parent
        if path.is_symlink() or path.parent.is_symlink() or root.is_symlink() or not re.fullmatch('[a-zA-Z0-9_-]+',root.name):
            continue
        data = read_json(path,{}) or {}
        if trial and data.get('loop') != 'atoms':
            continue
        gpu = gpu_state(data,path.parent,state)
        ledger = path.parent/'request-budget.json'
        calls = (read_json(ledger,{}) or {}).get('calls',[])
        stages, producers = [], {}
        roles = {}
        for call in calls:
            name = call.get('role') or 'unknown'
            role = roles.setdefault(name,dict(calls=0,tokens=0,errors=0,models=[],timed=0,seconds=0))
            model = str(call.get('model') or 'unknown')[:80]
            if model not in role['models']:
                role['models'].append(model)
            start, end = call.get('started'), call.get('finished')
            if isinstance(start,(int,float)) and isinstance(end,(int,float)) and end >= start:
                role['seconds'] += end-start
                role['timed'] += 1
            role['calls'] += 1
            role['tokens'] += (call.get('usage') or {}).get('total_tokens',0)
            role['errors'] += int(call.get('status')=='error')
        last = max(mtime(path) or 0, mtime(ledger) or 0)
        if trial:
            rounds = queue_rounds(path.parent)
            for r in rounds:
                for step in r['steps']:
                    for field in ('objective', 'detail', 'acceptance'):
                        step[field] = ''
            last = max(last,activity(path.parent,rounds))
            status = data.get('status') or ('building' if rounds else 'planning')
            check = root/'independent.json'
            if status == 'delivered' and check.is_file() and not check.is_symlink():
                passed = (read_json(check,{}) or {}).get('passed')
                if isinstance(passed,bool):
                    status = 'verified' if passed else 'failed_holdout'
            stages.append(dict(goal='Standalone trial',status=status,rounds=rounds))
            data = dict(status=status,progressive=direct_view(data))
        for i,goal in enumerate(data.get('outline',[])):
            folder = root/'stages'/str(i)/'engine'
            record = read_json(folder/'record.json',{}) or {}
            rounds = queue_rounds(folder, producers, i)
            status = record.get('status') or ('accepted' if i<len(data.get('memory',[])) else
                      'building' if data.get('current')==i else 'waiting')
            stages.append(dict(goal=str(goal)[:350]+('…' if len(str(goal))>350 else ''),status=status,rounds=rounds))
            last = max(last,activity(folder,rounds))
        terminal = bool(data.get('finished')) or data.get('status') not in ('planning','building','running','started')
        life = lifecycle(data.get('status'),terminal,last,now,gpu)
        if path not in recent and not life['active']:
            continue
        rows.append(dict(name=root.name,**life,status=data.get('status','unknown'),stages=stages,roles=roles,
                         parent=(data.get('parent') or {}).get('name'),
                         regression=(data.get('regression') or {}).get('passed'),
                         holdout=(data.get('independent') or {}).get('passed'),
                         started=data.get('started'),finished=data.get('finished'),
                         updated=last, direct=data.get('progressive') if trial else None,
                         role=(calls[-1].get('role') if calls and calls[-1].get('status')=='incomplete' else None),
                         calls=len(calls),tokens=sum((c.get('usage') or {}).get('total_tokens',0) for c in calls),
                         missing=sum(not c.get('usage') for c in calls)))
    return rows


def cpu_check(now):
    """Latest controller run. Only accept the fixed aggregate wire format."""
    folders = [p for p in (FACTORY/'cpu-checks').glob('*') if re.fullmatch(r'[0-9]{10}-[0-9]+(?:-[25](?:-local)?)?', p.name)]
    if not folders:
        return None
    folder = max(folders, key=lambda p: (int(p.name[:10]), mtime(p) or 0))
    started = int(folder.name[:10])
    result = dict(started=started, workers=[], commit=None)
    slots = int(folder.name.split('-')[2]) if folder.name.count('-') >= 2 else 2
    local_only = folder.name.endswith('-local')
    for slot in map(str, range(slots)):
        row = dict(status='missing', host='local' if local_only or slot == '0' else 'azure-vm')
        result['workers'].append(row)
        try:
            with (folder/slot).open('rb') as stream:
                raw = stream.read(180).decode('ascii').strip()
        except (OSError, UnicodeError):
            continue
        if not re.fullmatch(r'[a-f0-9]{40} (local|azure-vm) (running|failed|passed)( [0-9]{1,8}){3}', raw):
            continue
        sha, host, state, elapsed, tests, skipped = raw.split()
        if result['commit'] not in (None, sha) or int(skipped) > int(tests):
            continue
        result['commit'] = sha
        if state == 'running' and now - started > (1400 if not local_only and slot != '0' and host == 'local' else 700):
            state = 'stale'
        row.update(host=host, status=state, seconds=int(elapsed), tests=int(tests),
                   skipped=int(skipped), fallback=not local_only and slot != '0' and host == 'local')
    return result


def cpu_pool(now):
    root = FACTORY/'cpu-pool'
    config = read_json(root/'nodes.json', {})
    if not isinstance(config, dict):
        return []
    history = jsonl(root/'history.jsonl', tail=200)
    rows = []
    for host in ('rig','acer','azure-vm'):
        node = config.get(host)
        if not isinstance(node, dict) or type(node.get('slots')) is not int:
            continue
        status = read_json(root/(host+'.json'), {})
        stamp = status.get('at') if isinstance(status, dict) else None
        ready = host == 'rig' or (isinstance(stamp, (float,int)) and 0 <= now-stamp < 60
                                  and (root/(host+'.sock')).is_socket())
        if ready and host != 'rig' and (not isinstance(status.get('free_mb'), int) or status['free_mb'] < 1600):
            ready = False
        active = 0
        for i in range(min(node['slots'], 64)):
            try:
                with (root/f'{host}.{i}.slot').open() as slot:
                    fcntl.flock(slot, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                active += 1
            except OSError:
                pass
        kinds = [k for k in ('index','python','comparison') if k in (node.get('kinds') or [])]
        jobs = [r for r in history if isinstance(r,dict) and r.get('host') == host and r.get('kind') in kinds
                and isinstance(r.get('at'), (float,int)) and 0 <= now-r['at'] <= 86400]
        rows.append(dict(host=host, ready=ready, active=active, slots=node['slots'],
                         kinds=kinds, counts={k:sum(r['kind']==k for r in jobs) for k in kinds},
                         errors=sum(r.get('ok') is False for r in jobs)))
    return rows


def portfolio_status():
    root = FACTORY/'control78'
    manifest = read_json(root/'manifest.json',{}) or {}
    if not manifest.get('plan'):
        return None
    data = read_json(root/'summary.json',{}) or {}
    pairs = data.get('pairs',{})
    counts = {name:pairs.get(name,0) for name in ('both','solo_only','factory_only','neither','incomplete')}
    if any(type(n) is not int or n<0 for n in counts.values()):
        return None
    return dict(completed=len(data.get('rows',[])),planned=len(manifest['plan']),**counts)


def study_status(now, lease):
    """Expose counters and fixed lifecycle labels only. Candidate text stays private."""
    root = FACTORY/'study'
    if not (root/'tick').is_file():
        return None
    pending = any(w.get('name')=='study:local' for w in lease.get('waiting',[]))
    runs = [p for p in (root/'runs').glob('*/started.json') if re.fullmatch('[a-f0-9]{64}',p.parent.name)]
    if not runs:
        return dict(status='queued' if pending else 'waiting for evidence', calls=0)
    latest = max(runs,key=lambda p:mtime(p) or 0)
    job = latest.parent
    events = jsonl(job/'events.jsonl',tail=1)
    state = events[0].get('event') if events and isinstance(events[0],dict) else None
    active = (lease.get('holder') or {}).get('name')=='study:local'
    if state not in ('failed','awaiting_review','reviewed'):
        state = ('prototyping' if (job/'plan.json').exists() else 'reviewing') if active else 'inactive'
    calls = (read_json(job/'budget.json',{}) or {}).get('calls') or []
    return dict(status=state.replace('_',' '),calls=len(calls),queued=pending,
                started=mtime(latest),inputs=len(read_json(latest,{}) or {}))


def collect(now=None):
    now = now or time.time()
    state = read_json(LEASE/'state.json',{}) or {}
    resources = infra(now,state)
    issues = requests(now,state=state)
    summary = outcomes(issues)
    cutoff = time.strftime('%Y-%m-%dT%H:%M:%S',time.localtime(now-DAYS*86400))
    summary['interventions'] = sum(1 for event in jsonl(FACTORY/'loop/events.jsonl',tail=4000)
        if str(event.get('at',''))[:19] >= cutoff and any(mark in str(event.get('text',''))
            for mark in ('intervention:', 'stopped by hand', 'released by hand')))
    for issue in issues:
        for run in issue['runs']:
            run.pop('intent_key',None)
    return {'at': now, 'portfolio': portfolio_status(), 'study': study_status(now, resources.get('lease') or {}), 'pool': cpu_pool(now), 'cpu_check': cpu_check(now), 'inventory': inventory(), 'projects': projects(now,state), 'requests': issues, 'outcomes': summary, 'infra': resources}


# ---------------------------------------------------------------- page

COLORS = {'request': '#64748b', 'intent': '#8b5cf6', 'plan': '#6366f1', 'steps': '#0ea5e9', 'integration': '#14b8a6',
          'final': '#f59e0b', 'repairs': '#ef4444', 'verification': '#10b981', 'outcome': '#10b981'}
LABELS = {'request': 'setup + waiting for the GPU', 'intent': 'understand', 'final': 'final check', 'repairs': 'repair plan',
          'integration': 'integrate', 'outcome': 'outcome'}
STATUS = {'accepted': 'ok', 'delivered': 'ok', 'live': 'ok', 'verified': 'ok', 'running': 'run', 'waiting': 'wait',
          'exhausted': 'bad', 'rejected': 'bad', 'failed': 'bad', 'stopped': 'bad', 'refused': 'bad', 'interrupted': 'bad',
          'needs_input': 'warn', 'not built': 'bad', 'gaps': 'warn', 'ok': 'ok', 'not reached': 'wait'}

e = html.escape


def dur(seconds):
    seconds = int(seconds or 0)
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m'
    return f'{seconds // 3600}h{seconds % 3600 // 60:02d}m'


def clock(at):
    return time.strftime('%H:%M', time.localtime(at)) if at else ''


def pill(text):
    return f'<span class="pill {STATUS.get(str(text), "")}">{e(str(text))}</span>' if text else ''


def bar(spans, start, end, label=True):
    total = max(end - start, 1)
    out = []
    for span in spans:
        left = max(0.0, (span['start'] - start) / total * 100)
        width = max(0.4, min(100 - left, (span['end'] - span['start']) / total * 100))
        color = span.get('color') or COLORS.get(span.get('stage'), '#94a3b8')
        text = span.get('label') or LABELS.get(span.get('stage'), span.get('stage', ''))
        out.append(f'<div class="seg" style="left:{left:.2f}%;width:{width:.2f}%;background:{color}" '
                   f'title="{e(text)} {clock(span["start"])}–{clock(span["end"])} ({dur(span["end"] - span["start"])})">'
                   f'{e(text) if label and width > 6 else ""}</div>')
    return '<div class="track">' + ''.join(out) + '</div>'


def render_run(run, now):
    head = (f'<div class="runhead"><b>run {e(run["id"])}</b> {clock(run["start"])}–{clock(run["end"]) if run["finished"] else "now"} '
            f'· {dur(run["end"] - run["start"])} {pill(run["outcome"] or run["phase"])}'
            + (f' · code <code>{e(run["code"])}</code>' if run['code'] else '')
            + (f' · resumed {e(run["resumes"])}×' if run['resumes'] else '')
            + (f' · <a href="{e(run["pr"])}">pull request</a>' if run['pr'] else '') + '</div>')
    t = run.get('totals') or {}
    if t.get('attempts'):
        head += (f'<div class="totals">{t["accepted"]} steps accepted in {t["attempts"]} attempts · model {"—" if t.get("untimed") else dur(t["model_s"])}'
                 f' ({t["turns"]} turns, {t["prompt"] // 1000}k read, {t["generated"] // 1000}k written'
                 + (f', {t["generate_tps"]} tok/s' if t.get('generate_tps') else '') + ')'
                 f' · {"unattributed work" if t.get("untimed") else "tools"} {dur(t["tool_s"])} · checks and review {dur(t["check_s"])} · setup {dur(t["setup_s"])}'
                 f' · GPU wait {dur(t["gpu_wait_s"])} · whole run {dur(run["end"] - run["start"])}</div>')
    parts = [head, bar(run['stages'], run['start'], run['end'])]
    for rnd in run['rounds']:
        rows = []
        for step in rnd['steps']:
            spans = [{'start': step['start'], 'end': step['end'] or now, 'label': step['id'],
                      'color': {'ok': '#10b981', 'bad': '#ef4444', 'warn': '#f59e0b', 'run': '#0ea5e9'}.get(STATUS.get(step['status']), '#cbd5e1')}] \
                if step['start'] else []
            rows.append(f'<div class="steprow"><div class="stepname" title="{e(step["objective"])}">{e(step["id"])} {pill(step["status"])}'
                        + (f' <small>{e(str(step["attempts"]))} att · model {"—" if step.get("untimed") else dur(step["model_s"])} · {"unattributed" if step.get("untimed") else "tools"} {dur(step["tool_s"])}'
                           f' · checks {dur(step["check_s"])} · gpu wait {dur(step["gpu_wait_s"])}'
                           + (f' · {step["generate_tps"]} tok/s' if step.get('generate_tps') else '') + '</small>'
                           if step['attempts'] else '')
                        + (f'<div class="detail">{e(step["detail"] or step["acceptance"])}</div>' if step['detail'] or step['acceptance'] else '')
                        + f'</div>{bar(spans, run["start"], run["end"], label=False)}</div>')
        parts.append(f'<div class="round"><div class="roundname">{e(rnd["name"])}</div>{"".join(rows)}</div>')
    for repair in run['repairs']:
        parts.append(f'<div class="note repair"><b>repair → {e(repair["queue"] or "")}</b> {e(repair["diagnosis"])}</div>')
    if run['final']:
        f = run['final']
        parts.append(f'<div class="note final"><b>final check</b> {pill(f["decision"])} {e(f["summary"])}'
                     + ''.join(f'<div class="unmet">✗ {e(u)}</div>' for u in f['unmet']) + '</div>')
    if run['error']:
        parts.append(f'<div class="note bad"><b>error</b> {e(run["error"])}</div>')
    for key, label in (('heal', 'self-heal'), ('deploy', 'deploy'), ('explore', 'live test')):
        item = run[key]
        if item:
            word = item.get('outcome') or item.get('phase') or item.get('verdict')
            text = item.get('reason') or item.get('error') or item.get('summary') or ''
            extra = f' · {item["proposals"]} proposals' if item.get('proposals') else ''
            parts.append(f'<div class="note"><b>{label}</b> {pill(word)} {e(text)}{extra}</div>')
    return '<div class="run">' + ''.join(parts) + '</div>'


def navigation(active):
    links = [('/#home','Home'),('/#work','Work'),('/#apps','Applications'),('/#research','Research'),('/gpu','GPU')]
    return '<nav aria-label="Factory"><b>Factory</b>'+''.join(
        '<a href="'+url+'"'+(' aria-current="page"' if label==active else '')+'>'+label+'</a>'
        for url,label in links)+'</nav>'


def render(data):
    now = data['at']
    inf = data['infra']
    gpu = inf['gpu'] or {}
    lease = inf['lease']
    holder = lease['holder']
    router = '<span class="pill bad">router on CPU</span>' if inf['cpu_fallback'] == '1' else '<span class="pill ok">router on GPU</span>'
    cards = [
        f'<div class="card"><h3>GPU</h3><div class="big">{e(gpu.get("util", "?"))}%</div>'
        f'<div>{e(gpu.get("mem_used", "?"))} / {e(gpu.get("mem_total", "?"))} MiB · {e(gpu.get("temp", "?"))}°C</div>'
        f'<div>{router}</div></div>',
        f'<div class="card"><h3>GPU lease</h3><div><b>{e(holder["name"]) if holder else "free"}</b>'
        f'{" <small>(idle: CPU work)</small>" if holder and holder["idle"] else ""}</div>'
        + ''.join(f'<div class="wait">waiting: {e(w["name"] or "?")} <small>{e(w["cls"] or "")}</small></div>' for w in lease['waiting'])
        + '</div>',
        f'<div class="card"><h3>Disk</h3><div class="big">{inf["disk"]["used_pct"]}%</div><div>{inf["disk"]["free_gb"]} GB free</div></div>',
        f'<div class="card"><h3>Issue loop</h3><div>last round {e(str(inf["loop"]["at"] or "?"))[11:16]} '
        f'{pill("ok" if inf["loop"]["rc"] == 0 else "failed")}</div>'
        + ''.join(f'<div class="wait">{e(k)}: {v} hand actions</div>' for k, v in inf['loop']['interventions'].items() if v)
        + '</div>',
    ]
    services = ''.join(f'<tr><td>{e(s["name"])}</td><td>{pill(s.get("last"))}</td><td>{e(str(s.get("image") or ""))}</td>'
                       f'<td>{e(str(s.get("output") or s.get("url") or ""))[:120]}</td></tr>' for s in inf['services'])
    containers = ''.join(f'<tr><td>{e(c.get("name", ""))}</td><td>{e(c.get("status", ""))}</td><td>{e(c.get("image", ""))[:60]}</td></tr>'
                         for c in inf['containers'])
    bench = ''.join(f'<div class="mono">{e(line)}</div>' for line in inf['bench'])
    reqs = []
    for req in data['requests']:
        latest = req['runs'][0] if req['runs'] else None
        state = 'building' if req['active'] else (latest['outcome'] or latest['phase']) if latest else 'handled'
        log = ''.join(f'<div class="mono">{e(str(item["at"] or "")[5:16])} {e(item["text"])}</div>' for item in reversed(req['log']))
        runs = ''.join(render_run(run, now) for run in req['runs'][:4])
        older = f'<div class="muted">{len(req["runs"]) - 4} older runs not shown</div>' if len(req['runs']) > 4 else ''
        reqs.append(f'<details class="req" {"open" if req["active"] else ""}><summary><span class="issue">{e(req["issue"])}</span> '
                    f'{e(req["title"])} {pill(state)} <small>{len(req["runs"])} runs</small></summary>'
                    f'<div class="reqbody"><a href="{e(req["link"])}">issue thread</a>'
                    + (f'<div class="objective">{e(latest["objective"])}</div>' if latest and latest['objective'] else '')
                    + runs + older + f'<details class="log"><summary>loop log</summary>{log}</details></div></details>')
    legend = ''.join(f'<span class="key" style="background:{c}">{e(LABELS.get(k, k))}</span>' for k, c in COLORS.items())
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="30">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Factory</title><style>{CSS}</style><link rel="stylesheet" href="/factory.css"></head><body>{navigation("Work")}
<header><h1>Request timeline</h1><span class="muted">updated {clock(now)} · refreshes every 30 s · <a href="/gpu">GPU scheduler</a> · <a href="/api.json">data</a></span></header>
<section class="cards">{"".join(cards)}</section>
<h2>Requests <small class="legend">{legend}</small></h2>{"".join(reqs) or "<div class=muted>nothing in the last days</div>"}
<section class="cols"><div><h2>Services</h2><table>{services or "<tr><td>none</td></tr>"}</table>
<h2>Containers</h2><table>{containers or "<tr><td>none</td></tr>"}</table></div>
<div><h2>Benchmark queue</h2>{bench or "<div class=muted>idle</div>"}</div></section>
</body></html>'''


CSS = '''
:root{color-scheme:light dark;--bg:#0b1020;--fg:#e2e8f0;--muted:#94a3b8;--card:#141b2e;--line:#243049}
@media (prefers-color-scheme:light){:root{--bg:#f8fafc;--fg:#0f172a;--muted:#64748b;--card:#fff;--line:#e2e8f0}}
body{margin:0;padding:16px 24px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
a{color:#38bdf8}h1{margin:0;font-size:22px}h2{font-size:16px;margin:22px 0 8px}h3{margin:0 0 6px;font-size:13px;color:var(--muted);font-weight:600}
header{display:flex;gap:16px;align-items:baseline}.muted,small{color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin-top:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}.big{font-size:26px;font-weight:700}
.cols{display:grid;grid-template-columns:2fr 1fr;gap:16px}table{border-collapse:collapse;width:100%;background:var(--card)}
td{border-bottom:1px solid var(--line);padding:5px 8px;font-size:13px}.mono{font:12px ui-monospace,monospace;white-space:pre-wrap}
.pill{display:inline-block;white-space:nowrap;padding:0 8px;border-radius:999px;font-size:12px;background:#475569;color:#fff}
.pill.ok{background:#059669}.pill.bad{background:#dc2626}.pill.warn{background:#d97706}.pill.run{background:#0284c7}.pill.wait{background:#64748b}
.req{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:8px 0;padding:8px 12px}
.req>summary{cursor:pointer;font-size:15px}.issue{font-weight:700;margin-right:6px}.reqbody{margin-top:8px}
.objective{color:var(--muted);margin:6px 0 10px}.run{border-top:1px dashed var(--line);padding:10px 0}
.track{position:relative;height:20px;background:rgba(148,163,184,.12);border-radius:4px;margin:4px 0;overflow:hidden}
.seg{position:absolute;top:0;bottom:0;color:#fff;font-size:11px;line-height:20px;padding-left:4px;overflow:hidden;white-space:nowrap;border-right:1px solid rgba(0,0,0,.25)}
.round{margin:6px 0 2px}.roundname{font-size:12px;color:var(--muted);margin-top:6px}
.steprow{display:grid;grid-template-columns:minmax(260px,38%) 1fr;gap:10px;align-items:start}.stepname{font-size:13px}
.detail{color:var(--muted);font-size:12px}.totals{font-size:12px;color:var(--muted);margin-top:2px}.note{margin:6px 0;padding:6px 10px;border-left:3px solid #64748b;background:rgba(148,163,184,.08);font-size:13px}
.note.repair{border-color:#ef4444}.note.final{border-color:#f59e0b}.note.bad{border-color:#dc2626}.unmet{color:#f87171}
.wait{font-size:12px;color:var(--muted)}.legend .key{display:inline-block;color:#fff;font-size:11px;padding:0 6px;border-radius:4px;margin-left:4px}
.log{margin-top:6px}.log>summary{cursor:pointer;color:var(--muted)}
@media (max-width:800px){.cols,.steprow{grid-template-columns:1fr}}
'''



GPU_ZONE = ZoneInfo(os.environ.get("GFLO_FLOW_TIMEZONE", "UTC"))
CALLS = Path(os.environ.get("GFLO_FLOW_CALLS", LEASE / "calls.jsonl"))


def gpu_clock(stamp):
    return datetime.fromtimestamp(stamp, GPU_ZONE).strftime('%H:%M:%S') if stamp else ''


def gpu_duration(seconds):
    if 0 < seconds < 1:
        return f'{round(seconds*1000)} ms'
    return dur(seconds) if seconds >= 60 or not seconds else f'{seconds:g}s'


def gpu_activity(events, now):
    # A grant is scheduling evidence, never a utilization percentage or a completed answer.
    holds = [r for r in events if r['prior'] in ('held', 'borrowed') and 0 <= now-r['at'] < 3600]
    calls = []
    try:
        with CALLS.open('rb') as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 2_000_000))
            for line in stream:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and row.get('status') == 200 and 0 <= now-row['ts'] < 3600:
                        calls.append(row['ts'])
                except (KeyError, ValueError, TypeError):
                    continue
        count = str(len(calls))
    except OSError:
        count = '—'
    buckets = [[0, 0] for _ in range(60)]
    for slot, times in enumerate(([r['at'] for r in holds], calls)):
        for stamp in times:
            buckets[59-int((now-stamp)//60)][slot] += 1
    bars = ''
    for i, (n, m) in enumerate(buckets):
        label = f'{59-i}–{60-i} min ago · {n} holds · {m} calls'
        color = '#0ba58b' if m else '#818cf8' if n else 'var(--line)'
        height = min(100, 12 + 8*max(n, m)) if n or m else 3
        bars += f'<span title="{label}" style="flex:1;background:{color};height:{height}%"></span>'
    last = next((r for r in reversed(events) if r.get("at", 0) <= now), None)
    latest = ('Last transition · ' + e(last['name']) + ' → ' + e(last['phase']) + ' · ' +
              datetime.fromtimestamp(last['at'], GPU_ZONE).strftime('%b %d %H:%M:%S')) if last else 'No recorded transitions'
    last_call = f' · latest call {gpu_clock(max(calls))}' if calls else ''
    return f"""<h2>Activity · last hour</h2><section class="card">
<strong>{count} successful gateway calls · {len(holds)} completed holds · {gpu_duration(round(sum(r['seconds'] for r in holds), 3))} held</strong>
<div class="chart" style="height:68px;margin:12px 0">{bars}</div>
<small>60 min ago → now · 1 min bins · teal for calls, purple for holds only.
Recorded counts can overlap. One reply can take multiple calls. Local jobs can bypass the gateway.</small>
<p>{latest}{last_call}</p></section>"""


def gpu_stream(handler):
    handler.send_response(200)
    handler.send_header('Content-Type', 'text/event-stream')
    handler.send_header('Cache-Control', 'no-cache, no-transform')
    handler.send_header('X-Accel-Buffering', 'no')
    handler.end_headers()
    handler.connection.settimeout(8)
    files = [LEASE / name for name in ('health.json','events.jsonl')] + [CALLS]
    previous = None
    try:
        for i in range(600):
            versions = tuple(mtime(p) for p in files)
            changed = previous != versions or i % 120 == 0
            if changed or i % 24 == 0:
                handler.wfile.write(b'data: refresh\n\n' if changed else b': heartbeat\n\n')
                handler.wfile.flush()
            previous = versions
            time.sleep(.5)
    except OSError:
        pass


GPU_JS = """
const live = document.querySelector('#live');
let busy = false, pending = false;
async function refresh() {
  pending = true;
  if (busy) return;
  busy = true;
  try {
    while (pending) {
      pending = false;
      const res = await fetch('/gpu', {cache:'no-store', signal:AbortSignal.timeout(8000)});
      if (!res.ok) throw Error();
      const next = new DOMParser().parseFromString(await res.text(),'text/html').querySelector('#gpu');
      const old = document.querySelector('#gpu');
      if (old.querySelector('details').open) next.querySelector('details').open = true;
      old.replaceWith(next);
      live.textContent = stream.readyState === 1 ? 'Live · updates on change ' : 'Reconnecting · fallback refresh ';
    }
  } catch {live.textContent = 'Update failed · showing previous data ';}
  finally {busy = false;}
}
const stream = new EventSource('/gpu/events');
stream.onmessage = refresh;
stream.onerror = () => {live.textContent = 'Reconnecting · fallback refresh ';};
setInterval(() => {if (stream.readyState !== 1) refresh();}, 15000);
"""


def scheduler():
    data = read_json(LEASE / 'health.json', {}) or {}
    stale = not 0 <= time.time() - data.get('at', 0) <= 90
    alarm = 'Scheduler sample missing or stale' if stale else data.get('alarm')
    samples = data.get('history', [])
    rows = [] if stale else data.get("rows", [])
    events = jsonl(LEASE / "events.jsonl", 2000)
    if len(events) < 2000:
        events = jsonl(LEASE / "events.previous", 2000 - len(events)) + events
    waiting = [r for r in rows if r['phase'] == 'queued']
    queue = ''.join(f'<tr><td>{e(r["name"])}</td><td>{e("batch · priority turn" if r.get("aged") else r["cls"])}</td><td>{e(r["phase"])}</td>'
                    f'<td>{dur(r["age"])}</td></tr>' for r in rows)
    longest = max((r['age'] for r in waiting),default=0)
    notice = ('Longest current wait · '+dur(longest)+'. Handoffs occur between model calls.' if waiting else '')
    if waiting:
        delay = data.get('handoff_s')
        if delay is None:
            notice += ' Next turn time unknown.'
        else:
            when = 'at the next safe point' if delay <= 0 else f'in about {delay:.0f}s'
            notice += (f' First in line · {e(waiting[0]["name"])}. Next turn eligible {when} at sample time.'
                       ' Running calls must finish. Older workers and priority changes can delay the turn.')
    for row in rows:
        if row['phase'] in ('held', 'borrowed') and row['age'] >= 300:
            notice += f' Long hold · {dur(row["age"])} by {e(row["name"])}. Check utilization below.'
    service = {}
    for event in events:
        if event['prior'] in ('held', 'borrowed'):
            source = event['name'].partition(':')[0]
            total, longest_hold = service.get(source, (0, 0))
            service[source] = total + event['seconds'], max(longest_hold, event['seconds'])
    workloads = ''.join(f'<tr><td>{e(source)}</td><td>{gpu_duration(total)}</td><td>{gpu_duration(peak)}</td></tr>'
                        for source, (total, peak) in sorted(service.items(), key=lambda item: item[1], reverse=True))
    recent = ''.join(f'<tr><td>{gpu_clock(r["at"])}</td><td>{e(r["name"])}</td>'
                     f'<td>{e(r["prior"] or "new")} → {e(r["phase"])}</td><td>{gpu_duration(r["seconds"])}</td></tr>'
                     for r in reversed(events[-40:]))
    waits = ''
    for cls in ('interactive', 'factory', 'batch'):
        values = sorted(r['seconds'] for r in events if r['prior'] == 'queued' and
                        r['phase'] in ('held', 'borrowed', 'nested') and r['cls'] == cls)
        if values:
            waits += f'<tr><td>{cls}</td><td>{len(values)}</td>' + ''.join(
                f'<td>{values[(len(values)*p-1)//100]:.1f}s</td>' for p in (50, 95, 99)) + '</tr>'
    measured = [s for s in samples if s["util"] is not None]
    quiet_count = sum(s["quiet"] for s in measured)
    bars = ''
    for s in samples:
        color = '#64748b' if s['util'] is None else '#fbbf24' if s['quiet'] else '#00887b'
        label = f'{gpu_clock(s["at"])} · {s["name"]} · {s["phase"]} · {s["util"]}% · {s["waiting"]} waiting'
        bars += f'<span title="{e(label)}" style="flex:1;background:{color};height:{7 if s["util"] is None else min(100,max(0,s["util"]))}%"></span>'
    latest = samples[-1].get("util") if samples and not stale else None
    utilization = "unavailable" if latest is None else f"{latest:g}%"
    details = "".join(f"<tr><td>{gpu_clock(s['at'])}</td>"
                      f"<td>{e(s['name'])}</td><td>{s['util'] if s['util'] is not None else '—'}</td>"
                      f"<td>{s['waiting']}</td></tr>" for s in reversed(samples))
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><noscript><meta http-equiv="refresh" content="30"></noscript><script src="/gpu.js" defer></script>
<meta name="viewport" content="width=device-width, initial-scale=1"><title>GPU scheduler</title>
<style>{CSS}
body{{max-width:1080px;margin:auto;overflow-wrap:anywhere}}th{{text-align:left;padding:6px;color:var(--muted);font-size:13px}}
.pill{{white-space:normal}}td,th{{padding:6px}}@media(max-width:500px){{body{{padding:12px}}td,th{{font-size:12px;padding:4px}}}}.chart{{display:flex;align-items:end;height:108px;gap:1px}}
</style><link rel="stylesheet" href="/factory.css"></head><body>{navigation("GPU")}<header><h1>GPU scheduler</h1><a class="primary" href="/#ask">+ New request</a></header>
<small id="live">Connecting…</small><main id="gpu"><div class="pill {"bad" if alarm else "ok"}">{e(alarm or "Monitoring")}</div>
<small> Last sample {gpu_clock(data.get("at")) or "unavailable"} · {e(GPU_ZONE.key)}</small>
{gpu_activity(events, time.time())}
<section class="cards">
<div class="card">Runnable queue<div class="big">{"—" if stale else len(waiting)}</div>Longest wait {"—" if stale else dur(max((r["age"] for r in waiting),default=0))}</div>
<div class="card">Parked<div class="big">{"—" if stale else sum(r["phase"]=="parked" for r in rows)}</div>Doing work off GPU</div>
<div class="card">Quiet with demand<div class="big">{"—" if stale or data.get("phase") == "unknown" else dur(data.get("seconds"))}</div>Current sampled stretch</div></section>
<h2>Lease and queue · sampled</h2><p>{notice}</p><table><tr><th>Job</th><th>Class</th><th>State</th><th>Time in state</th></tr>
{queue or '<tr><td colspan="4">' + ("No current lease data" if stale else "Free at last sample") + '</td></tr>'}</table>
<h2>GPU utilization · {utilization}</h2><div class="card"><div class="chart">{bars}</div>
<small>{gpu_clock(samples[0]["at"]) if samples else ""} – {gpu_clock(data.get("at"))} · {quiet_count} quiet samples with demand out of {len(measured)} measured ·
<span style="color:#fbbf24">Amber</span> marks low activity with work waiting. Grey means missing data. Hardware is sampled about every 30 seconds. Short runs can fall between samples.</small></div>
<details><summary>Utilization samples</summary><table><tr><th>Time</th><th>Owner</th><th>GPU %</th><th>Waiting</th></tr>{details}</table></details>
<h2>Lease time by workload</h2>
<small>Completed held and borrowed periods in the last {len(events)} transitions, grouped by job prefix. Excludes idle and queued time. GPU utilization is measured separately.</small>
<table><tr><th>Workload</th><th>Total</th><th>Longest hold</th></tr>
{workloads or '<tr><td colspan="3">No completed holds recorded</td></tr>'}</table>
<h2>Wait before grant</h2><table><tr><th>Class</th><th>Grants</th><th>p50</th><th>p95</th><th>p99</th></tr>
{waits or '<tr><td colspan="5">No grants recorded yet</td></tr>'}</table>
<small>Last {len(events)} transitions. Each return to the queue starts a new wait.</small>
<h2>Recent transitions</h2><table><tr><th>Time</th><th>Job</th><th>Transition</th><th>Prior duration</th></tr>
{recent}</table></main></body></html>'''


ORIGIN = 'https://factory.ts.vpn.lmgx.site'


def forge_call(token, path, payload=None):
    """Fixed HTTPS destination. Never follow a redirect with credentials or log a request."""
    import http.client
    conn = http.client.HTTPSConnection('git.ts.vpn.lmgx.site', timeout=12)
    try:
        conn.request('GET' if payload is None else 'POST', '/api/v1/repos/'+path,
                     None if payload is None else json.dumps(payload),
                     {'Authorization': 'token '+token, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status in (401,403,404):
            raise PermissionError
        if not 200 <= response.status < 300:
            raise OSError
        raw = response.read(4_194_305)
        if len(raw)>4_194_304:
            raise OSError
        return json.loads(raw)
    except (http.client.HTTPException, json.JSONDecodeError) as error:
        raise OSError from error
    finally:
        conn.close()


def conversation(data, token, call=forge_call):
    repo, action = data.get('repo'), data.get('action')
    check_only = action in ('check_create','check_reply')
    if check_only:
        action = action.removeprefix('check_')
    if not isinstance(repo,str) or repo not in {a['repo'] for a in inventory()}:
        raise ValueError('Choose a Factory repository.')
    message = data.get('body')
    if action in ('create','reply') and (not isinstance(message,str) or not message.strip() or '<!-- gflo:' in message or '<!-- factory-receipt:' in message):
        raise ValueError('Write a message without Factory control markers.')
    if action == 'create':
        kind, title = data.get('kind'), data.get('title')
        if kind not in ('question','change','project') or not isinstance(title,str) or not 1 <= len(title.strip()) <= 255:
            raise ValueError('Choose a request type and a short title.')
        labels = {item['name']:item['id'] for item in call(token,repo+'/labels?limit=50')}
        if 'factory' not in labels or kind not in labels:
            raise ValueError('Required labels missing. Review this repository in Forgejo.')
        payload = dict(title=title.strip(),body=message,labels=[labels['factory'],labels[kind]])
        def created(issue):
            return dict(number=issue['number'], routed={'factory',kind} <= {l['name'] for l in issue.get('labels') or []})
        return submit(FACTORY,data.get('operation'),token,call,repo+'/issues',payload,created,check_only=check_only)
    n = data.get('number')
    if type(n) is not int or n <= 0 or action not in ('read','reply'):
        raise ValueError('Invalid conversation.')
    path = f'{repo}/issues/{n}'
    issue = call(token,path)
    if issue.get('pull_request'):
        raise ValueError('Use Forgejo to review a pull request.')
    labels = {l['name'] for l in issue.get('labels') or []}
    writable = issue['state']=='open' and 'factory' in labels and 'factory-proposed' not in labels
    if action == 'reply':
        def validate():
            if not writable:
                raise ValueError('This thread is closed or awaiting review. Open it in Forgejo.')
            if data.get('updated') != issue['updated_at']:
                raise ValueError('The conversation changed. Refresh and review it before sending.')
        return submit(FACTORY,data.get('operation'),token,call,path+'/comments',dict(body=message),lambda _: dict(number=n),validate,check_only=check_only)
    def post(row):
        body = re.sub(r'\r?\n\r?\n<!-- factory-receipt:[a-f0-9]{32} -->\s*$', '', row.get('body') or '')
        return dict(author=row['user']['login'],body=body,at=row['created_at'])
    comments = []
    for page in range(1,11):
        batch = call(token,path+f'/comments?limit=50&page={page}')
        comments.extend(batch)
        if not batch or len(comments)>=issue.get('comments',0):
            break
    return dict(number=n,title=issue['title'],state=issue['state'],updated=issue['updated_at'],writable=writable,
                messages=[post(issue)]+[post(c) for c in comments],partial=len(comments)<issue.get('comments',0))


class Observer:
    """One local read-only inference at a time. Never forward credentials or logs."""
    def __init__(self):
        self.lock = threading.Lock()
        self.next_at = 0

    def ask(self, question, cache):
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1500:
            return 400, dict(error='Enter a question up to 1,500 characters.')
        if not self.lock.acquire(False):
            return 429, dict(error='Hermes is answering another question. Try again shortly.')
        try:
            if time.monotonic() < self.next_at:
                return 429, dict(error='Please wait a few seconds before asking again.')
            self.next_at = time.monotonic() + 15
            data = cache.get()
            at = data['at']
            if not 0 <= time.time() - at <= 30:
                return 503, dict(error='Factory data is stale. Refresh before asking.')
            lease = data['infra'].get('lease') or {}
            waiting = lease.get('waiting')
            facts = dict(active_requests=sum(bool(r.get('active')) for r in data['requests']),
                         gpu_waiters=len(waiting) if isinstance(waiting, list) else None)
            evidence = projection.load(HOME / "skills-lab")
            if evidence is not None:
                facts["skill_revision"] = evidence
            prompt = json.dumps(dict(dashboard=facts, question=question.strip()), ensure_ascii=False)
            result = subprocess.run(
                ['timeout', '-k', '5', '95', str(HOME/'.local/bin/gpu-lease'), 'run', '--class', 'interactive',
                 '--name', 'hermes-observer', '--wait-max', '45', '--',
                 'python3', '-B', str(FACTORY/'hermes81/observer.py'), '--dashboard'],
                input=prompt, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=100)
            if result.returncode in (124, 137):
                return 504, dict(error='Local inference timed out. Check GPU activity before retrying.')
            if result.returncode == 75:
                return 503, dict(error='GPU lease unavailable. Check the GPU queue and retry.')
            _, marker, answer = result.stdout.partition('Hermes ready. Tools disabled.\n')
            if result.returncode or not marker or not answer.strip():
                return 503, dict(error='Local Hermes is unavailable. Try again later.')
            return 200, dict(answer=answer.strip(), at=at, facts=facts)
        except subprocess.TimeoutExpired:
            return 504, dict(error='Local inference timed out. Check GPU activity before retrying.')
        except (OSError, KeyError, TypeError, ValueError):
            return 503, dict(error='Local observer data is unavailable.')
        finally:
            self.lock.release()


class Cache:
    def __init__(self, ttl=10):
        self.ttl, self.at, self.data, self.lock = ttl, 0, None, threading.Lock()

    def get(self):
        with self.lock:
            if self.data is None or time.time() - self.at > self.ttl:
                self.data, self.at = collect(), time.time()
            return self.data


def serve(bind, port):
    cache = Cache()
    observer = Observer()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            def send(status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type','application/json')
                self.send_header('Cache-Control','no-store')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            if (self.path not in ('/conversation', '/hermes') or self.headers.get('Origin') != ORIGIN or
                    self.headers.get('Host') != ORIGIN.split('//')[1] or
                    self.headers.get('Content-Type') != 'application/json' or 'Transfer-Encoding' in self.headers):
                return send(403,dict(error='Use the secure Factory dashboard.'))
            if self.path == "/hermes":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 10000:
                        return send(413, dict(error="Question too long."))
                    self.connection.settimeout(10)
                    data = json.loads(self.rfile.read(size))
                except (ValueError, RecursionError, OSError):
                    return send(400, dict(error="Invalid question."))
                return send(*observer.ask(data.get("question") if isinstance(data, dict) else None, cache))
            auth = self.headers.get('Authorization','')
            if not re.fullmatch(r'Bearer [a-zA-Z0-9_-]{32,128}',auth):
                return send(401,dict(error='Enter a Forgejo issue token.'))
            try:
                size = int(self.headers.get('Content-Length','0'))
                if not 0 < size <= 131072:
                    return send(413,dict(error='Messages must fit within 128 KiB.'))
                self.connection.settimeout(15)
                data = json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError('Invalid request.')
                result = conversation(data,auth[7:])
            except Unconfirmed:
                return send(409,dict(error='Delivery unconfirmed. Check Forgejo before editing the message or switching tokens.'))
            except sqlite3.Error:
                return send(503,dict(error='Submission history unavailable. Check Forgejo before retrying.'))
            except PermissionError:
                return send(403,dict(error='Check the repository, token and issue permissions.'))
            except (json.JSONDecodeError,UnicodeError,RecursionError):
                return send(400,dict(error='Invalid message format.'))
            except ValueError as exc:
                return send(400,dict(error=str(exc)))
            except (OSError,KeyError,TypeError):
                return send(502,dict(error='Could not confirm the result. Check Forgejo before retrying.'))
            send(200,result)

        def do_GET(self):
            path = self.path.split('?')[0]
            if path == '/health':
                body, kind = b'ok\n', 'text/plain'
            elif path == "/factory.css":
                body, kind = Path(__file__).with_name("factory.css").read_bytes(), "text/css"
            elif path == '/gpu/events':
                return gpu_stream(self)
            elif path == '/gpu.js':
                body, kind = GPU_JS.encode(), 'text/javascript; charset=utf-8'
            elif path == "/gpu":
                body, kind = scheduler().encode(), "text/html; charset=utf-8"
            elif path == '/research.js':
                body = Path(__file__).with_name('research.js').read_bytes()
                kind = 'text/javascript; charset=utf-8'
            elif path == '/research':
                kind = 'text/html; charset=utf-8'
                try:
                    snapshot = FACTORY / 'research' / 'review.json'
                    data = snapshot.read_bytes()
                    studies = json.loads(data)
                    if not isinstance(studies, list) or not studies:
                        raise ValueError('missing studies')
                    page = Path(__file__).with_name('research.html').read_bytes()
                    page = page.replace(b'<!--continuous-->', projection.continuous(HOME/'.local/state/gflo-continuous', 'factory'))
                    body = page.replace(b'>[]</script>', b'>'+data.replace(b'<', b'\\u003c')+b'</script>')
                except (OSError, ValueError):
                    body = b'<p>No published study available. <a href="/#research">Factory</a></p>'
            elif path in ('/', '/control', '/control.js'):
                file = 'control.js' if path == '/control.js' else 'control.html'
                body = Path(__file__).with_name(file).read_bytes()
                kind = 'text/javascript' if path == '/control.js' else 'text/html; charset=utf-8'
            elif path == '/api.json':
                body, kind = json.dumps(cache.get()).encode(), 'application/json'
            elif path == '/timeline':
                body, kind = render(cache.get()).encode(), 'text/html; charset=utf-8'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            if path in ('/gpu', '/gpu.js', '/research', '/research.js'):
                self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'" +
                             ("; script-src 'self'; connect-src 'self'" if path in ('/', '/control', '/gpu', '/research') else ""))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer((bind, port), Handler).serve_forever()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('serve')
    run.add_argument('--bind', default='100.64.0.5')
    run.add_argument('--port', type=int, default=18210)
    sub.add_parser('json')
    args = parser.parse_args(argv)
    if args.command == 'json':
        print(json.dumps(collect(), indent=1))
    else:
        serve(args.bind, args.port)


if __name__ == '__main__':
    main()
