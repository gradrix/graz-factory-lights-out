"""Single-turn, text-only Skills Lab checks. Tool-use benchmarks belong in Harbor."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit


def _post(connection, path, headers, payload):
    """No redirects, proxy environment, error bodies or raw exceptions in traces."""
    try:
        connection.request('POST', path, json.dumps(payload), {'Content-Type': 'application/json', **headers})
        response = connection.getresponse()
        if response.status != 200:
            return dict(error=f'Model endpoint returned HTTP {response.status}')
        return json.loads(response.read(4 * 1024 * 1024))
    finally:
        connection.close()


def _local(payload):
    key = (Path.home()/'.local/state/gflo-router/api-key').read_text().strip()
    router = http.client.HTTPConnection('127.0.0.1', int(os.getenv('SKILLS_ROUTER_PORT', '18000')), timeout=600)
    return _post(router, '/v1/chat/completions', {'Authorization': f'Bearer {key}'}, payload)


def _leased(payload, priority):
    lease = os.getenv('GPU_LEASE_BIN', str(Path.home()/'.local/bin/gpu-lease'))
    args = [lease, 'run', '--name', 'skills:trial', '--class', priority, '--wait-max', '1800',
            '--', sys.executable, '-I', str(Path(__file__).resolve())]
    start = time.monotonic()
    child = subprocess.run(args, input=json.dumps(payload).encode(), capture_output=True,
                           env={k: v for k, v in os.environ.items() if k != 'SKILLS_GATEWAY_TOKEN'})
    elapsed = time.monotonic() - start
    if child.returncode == 75 and b"not granted within 1800 s" in child.stderr:
        return dict(error="queue_timeout"), elapsed
    if child.returncode:
        return dict(error=f'GPU job exited {child.returncode}'), elapsed
    result, duration = json.loads(child.stdout)
    return result, max(0, elapsed - duration)


def _hosted_check(job):
    if __package__:
        from .promote import PATTERNS
    else:
        from promote import PATTERNS
    target = urlsplit(os.getenv('SKILLS_GATEWAY', ''))
    if (target.scheme != 'https' or not target.hostname or target.username or target.query or target.fragment
            or not os.getenv('SKILLS_GATEWAY_TOKEN')):
        raise ValueError('Hosted runs need an HTTPS gateway and a scoped token')
    private = Path(os.getenv('SKILLS_LAB', Path.home()/'skills-lab'))/'state/private-terms.txt'
    terms = private.read_text().casefold().splitlines() if private.exists() else []
    for text in [*job['arms'].values(), *(case['prompt'] for case in job['cases'])]:
        if any(pattern.search(text) for pattern in PATTERNS.values()) or any(t and t in text.casefold() for t in terms):
            raise ValueError('Private content detected. Use a local model or redact the inputs.')


def _call(model, skill, prompt, limit, priority):
    messages = [dict(role='user', content=prompt)]
    payload = dict(model=model, messages=messages, max_tokens=limit)
    if model.startswith('claude-'):
        target = urlsplit(os.environ['SKILLS_GATEWAY'])
        path = target.path.rstrip('/').removesuffix('/v1') + '/v1/messages'
        if skill:
            payload['system'] = skill
        headers = {'anthropic-version': '2023-06-01', 'x-api-key': os.environ['SKILLS_GATEWAY_TOKEN']}
        return _post(http.client.HTTPSConnection(target.netloc, timeout=300), path, headers, payload), 0
    if skill:
        messages.insert(0, dict(role='system', content=skill))
    return _leased(payload, priority)


def _trial(model, arm, skill, case, repeat, limit, priority):
    row = dict(model=model, arm=arm, case=case['name'], kind=case['kind'], repeat=repeat,
               prompt=case['prompt'], output='', missing=[], violations=[], passed=False,
               score=None, error='', tokens_in=0, tokens_out=0, wait_s=0)
    start = time.monotonic()
    try:
        result, wait = _call(model, skill, case['prompt'], limit, priority)
        row['wait_s'] = round(wait, 3)
        if result.get('error'):
            row['error'] = 'Model or scheduler rejected the request'
            if not model.startswith("claude-") and result["error"] == "queue_timeout":
                row["error"] = "GPU queue timed out before inference"
            return row
        usage = result['usage']
        if model.startswith('claude-'):
            row.update(tokens_in=int(usage['input_tokens']), tokens_out=int(usage['output_tokens']))
            text = '\n'.join(block['text'] for block in result['content'] if block['type'] == 'text')
            complete = result['stop_reason'] == 'end_turn'
        else:
            row.update(tokens_in=int(usage['prompt_tokens']), tokens_out=int(usage['completion_tokens']))
            choice = result['choices'][0]
            text = choice['message']['content']
            complete = choice['finish_reason'] == 'stop'
        if not isinstance(text, str) or not text.strip() or not complete:
            row['error'] = 'Empty or incomplete response'
            return row
        row['output'] = text
        answer = text.casefold()
        row['missing'] = [s for s in case['required'] if s.casefold() not in answer]
        row['violations'] = [s for s in case['forbidden'] if s.casefold() in answer]
        if case['required'] or case['forbidden']:
            row['passed'] = not (row['missing'] or row['violations'])
            row['score'] = int(row['passed'])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, http.client.HTTPException):
        row['error'] = 'Model unavailable or malformed response'
    finally:
        row['seconds'] = round(max(0, time.monotonic() - start - row['wait_s']), 3)
    return row


def _summary(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row['model'], row['arm']), []).append(row)
    summary = []
    for (model, arm), group in groups.items():
        scores = [r['score'] for r in group]
        score = None if None in scores else sum(scores) / len(scores)
        totals = {k: round(sum(r[k] for r in group), 3) for k in ('tokens_in', 'tokens_out', 'seconds', 'wait_s')}
        summary.append(dict(model=model, arm=arm, runs=len(group), errors=sum(bool(r['error']) for r in group),
                            score=score, diff=None, **totals))
    base = {s['model']: s['score'] for s in summary if s['arm'] == 'none'}
    for item in summary:
        if item['score'] is not None and base.get(item['model']) is not None:
            item['diff'] = item['score'] - base[item['model']]
    return summary


def trial_key(row):
    return row['model'], row['repeat'], row['case'], row['arm']


def _retryable(row, legacy):
    if row['model'].startswith('claude-') or 'prior_wait_s' in row:
        return False
    if row['error'] == 'GPU queue timed out before inference':
        return True
    # Older local rows collapsed a full lease timeout into a generic failure.
    return (legacy and row["error"] == 'Model or scheduler rejected the request' and row['wait_s'] >= 1800
            and not row['seconds'] and not row['tokens_in'] and not row['tokens_out'] and not row['output'])


def run(job, progress):
    """Allocate equal output ceilings. Rotate order between repeats to reduce order effects."""
    models, arms, cases = job['models'], list(job['arms'].items()), job['cases']
    count = len(models) * len(arms) * len(cases) * job['repeats']
    if count <= 0 or job['budget'] < count or job['priority'] not in ('factory', 'batch'):
        raise ValueError('Check priority and allow at least one output token per trial')
    limit = min(2048, job['budget'] // count)
    if any(model.startswith('claude-') for model in models):
        _hosted_check(job)
    rows = []
    saved = {trial_key(r): r for r in job.get("rows", [])}
    for model in models:
        for i in range(job['repeats']):
            for case in cases:
                for arm, skill in (reversed(arms) if i % 2 else arms):
                    key = (model, i + 1, case["name"], arm)
                    row = saved.get(key)
                    if row is None:
                        row = _trial(model, arm, skill, case, i+1, limit, job["priority"])
                    if _retryable(row, legacy=key in saved):
                        # Persist the retry before waiting. A restart cannot start another retry.
                        pending = dict(row, prior_wait_s=row["wait_s"], prior_error=row["error"])
                        progress(pending)
                        row = _trial(model, arm, skill, case, i+1, limit, job["priority"])
                        row.update(prior_wait_s=pending["prior_wait_s"], prior_error=pending["prior_error"])
                        row["wait_s"] = round(row["wait_s"] + pending["prior_wait_s"], 3)
                    if row is not saved.get(key):
                        progress(row)
                    rows.append(row)
    return dict(rows=rows, summary=_summary(rows))


if __name__ == '__main__':
    started = time.monotonic()
    print(json.dumps([_local(json.load(sys.stdin)), time.monotonic() - started]))
