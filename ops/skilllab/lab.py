#!/usr/bin/env python3
"""Skills lab (unit 31): does a skill help a local model in a plain agent harness?

A trial cell is one arm (a skill directory, or `none`) on a fixed task list, each task run k times through Harbor with
the Pi agent, its model calls going through the GPU relay (`ops/gpu/relay.py`). This module holds the parts that need
no GPU:

  lab.py pick SUITE_DIR --n N [--split search|heldout] [--complexity standard] [--images python,node] > tasks.txt
      a fixed task list: stratified by archetype, ordered by a salted hash, split by task (never by sample)
  lab.py rows JOB_DIR --arm ARM [--calls calls.jsonl] > rows.jsonl
      one row per trial: score (mean of the verifier's reward dimensions), passed (all dimensions 1), turns, tool calls,
      tokens, agent seconds without GPU waits, whether the agent opened a SKILL.md, exceptions
  lab.py compare ROWS.jsonl... --arm ARM [--base none] [--json]
      per-task paired differences (arm minus base, each the mean over its samples) with a task bootstrap interval for
      every metric; the base arm's own split-half difference is the noise floor. Verdict for the score: helps when
      the 90% interval is above 0 and the gain exceeds the noise floor, hurts when it is below 0, else no evidence.

Rows never hold task text or model output, so results can be committed as aggregates.
"""
import argparse
import hashlib
import json
import random
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

def _exposure():
    # The CPU worker copies only lab.py for comparisons. Auditing runs on the lab host.
    if __package__:
        from . import exposure
    else:
        import exposure
    return exposure


SALT = 'unit31'
HELDOUT_SHARE = 0.4
METRICS = ('score', 'passed', 'turns', 'tool_calls', 'tokens_in', 'tokens_out', 'agent_s')
LOWER_IS_BETTER = {'turns', 'tool_calls', 'tokens_in', 'tokens_out', 'agent_s'}


def _rank(name, salt=SALT):
    return int(hashlib.sha256(f'{salt}:{name}'.encode()).hexdigest(), 16)


def split_of(name):
    return 'heldout' if _rank(name, SALT + ':split') % 1000 < HELDOUT_SHARE * 1000 else 'search'


def _toml_field(text, key):
    found = re.search(rf'^{key}\s*=\s*"([^"]*)"', text, re.M)
    return found.group(1) if found else None


def tasks_of(suite):
    """(name, archetype, complexity, base image) for every task directory of a downloaded Harbor dataset."""
    out = []
    for toml in sorted(Path(suite).glob('*/task.toml')):
        text = toml.read_text()
        image = re.search(r'base_image_pins\]\s*\n"([^":@]+)', text)
        out.append({'name': _toml_field(text, 'name') or toml.parent.name, 'dir': toml.parent.name, 'archetype': _toml_field(text, 'archetype'),
                    'complexity': _toml_field(text, 'complexity'), 'split': _toml_field(text, 'split'), 'image': image.group(1) if image else None})
    return out


def pick(tasks, n, split='search', complexity=None, images=None):
    """n tasks, round-robin over archetypes (each archetype's tasks in salted-hash order), only from the given split."""
    pool = [t for t in tasks if split_of(t['name']) == split
            and (not complexity or t['complexity'] in complexity)
            and (not images or (t['image'] or '').rsplit('/', 1)[-1] in images)]
    by_kind = defaultdict(list)
    for t in sorted(pool, key=lambda t: _rank(t['name'])):
        by_kind[t['archetype']].append(t)
    kinds = sorted(by_kind, key=lambda k: _rank(k))
    chosen = []
    while len(chosen) < n and any(by_kind.values()):
        for kind in kinds:
            if by_kind[kind] and len(chosen) < n:
                chosen.append(by_kind[kind].pop(0))
    return chosen


def _time(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp() if text else None


def skill_opened(steps):
    for step in steps:
        for call in step.get('tool_calls') or []:
            if 'SKILL.md' in json.dumps(call.get('arguments') or {}):
                return True
    return False


def trace_signals(steps):
    """Conservative tool request evidence only. A request can fail or be unrelated."""
    selected = set()
    tested = False
    for step in steps:
        pending = set()
        for call in step.get('tool_calls') or []:
            args = call.get('arguments')
            if not isinstance(args, dict):
                continue
            tool = call.get('function_name')
            command = str(args.get('command') or '').strip() if tool == 'bash' else ''
            if selected and re.search(r'(?:^|&&\s*|;\s*)(?:pytest|python3? -m (?:pytest|unittest)|npm test|make test|go test|cargo test)\b', command):
                tested = True
            path = str(args.get('path')) if tool == 'read' else ''
            if command.startswith('cat '):
                path = command.split()[1].strip("'\"")
            match = re.fullmatch(r'/root/\.agents/skills/([\w.-]+)/SKILL\.md', path)
            if match:
                pending.add(match[1])
        selected.update(pending)
    return dict(selected=sorted(selected), test_after_read=tested)


def _union(spans):
    """Total length of the union of (start, end) spans."""
    total, reach = 0.0, None
    for a, b in sorted(spans):
        if b <= a:
            continue
        if reach is None or a > reach:
            total += b - a
            reach = b
        elif b > reach:
            total += b - reach
            reach = b
    return total


def row_of(trial_dir, arm, calls=(), *, files=...):
    trial = Path(trial_dir)
    if files is ...:
        files = _exposure().assets(trial, arm)
    result = json.loads((trial / 'result.json').read_text())
    rewards = ((result.get('verifier_result') or {}).get('rewards')) or {}
    values = [float(v) for v in rewards.values() if isinstance(v, (int, float))]
    agent = result.get('agent_result') or {}
    execution = result.get('agent_execution') or {}
    start, end = _time(execution.get('started_at')), _time(execution.get('finished_at'))
    steps = []
    trajectory = trial / 'agent' / 'trajectory.json'
    if trajectory.exists():
        steps = json.loads(trajectory.read_text()).get('steps') or []
    inside = [c for c in calls if start is not None and end is not None and start <= c.get('ts', 0) <= end + 5]
    mine = [c for c in inside if not c.get('wait_open')]
    # Time the GPU was not ours while this run went: the union of the waits of the calls in its window. Parallel trials
    # of a cell share one relay (2026-12-15), so their calls interleave and wait together: a sum would count one wait
    # once per trial. Run one at a time, the waits never overlap and the union is their sum.
    spans = [(c['ts'] - (c.get('seconds') or 0) - c['gpu_wait_s'], c['ts'] - (c.get('seconds') or 0))
             for c in mine if c.get('gpu_wait_s') and c.get('status') != 499]
    # a wait the run never saw end (the run was cut off while it waited): from its start to the run's end
    finished = {c.get('id') for c in calls if not c.get('wait_open')}
    spans += [(c['ts'], end) for c in inside if c.get('wait_open') and c.get('id') not in finished]
    waited = _union(spans)
    exception = result.get('exception_info')
    row = {
        **_exposure().audit(trial, files),
        'arm': arm, 'task': result.get('task_name'), 'trial': result.get('trial_name'),
        'score': round(statistics.fmean(values), 4) if values else None,
        'passed': (all(v >= 1.0 for v in values) if values else None),
        'dims': {k: v for k, v in rewards.items() if isinstance(v, (int, float))},
        'turns': sum(1 for s in steps if s.get('source') == 'agent'),
        'tool_calls': sum(len(s.get('tool_calls') or []) for s in steps),
        'tokens_in': agent.get('n_input_tokens'), 'tokens_out': agent.get('n_output_tokens'),
        'tokens_cached': agent.get('n_cache_tokens'),
        'agent_s': round(end - start - waited, 1) if start is not None and end is not None else None,
        'gpu_wait_s': round(waited, 1),
        # model replies from the run's own trajectory: the relay's log mixes the calls of parallel trials
        'model_calls': sum(1 for s in steps if s.get('source') == 'agent') if steps else len(mine), 'skill_opened': skill_opened(steps),
        'exception': (exception or {}).get('exception_type') if isinstance(exception, dict) else (str(exception) if exception else None),
        'reward_valid': result.get('reward_valid'),
        'ended_on_cut': ended_on_cut(trial),
        'trace': trace_signals(steps) if steps else None,
    }
    if agent.get('n_input_tokens') == 0:  # the agent never got a model answer (relay down): no measurement
        row.update({m: None for m in METRICS}, exception='no model answer', reward_valid=False)
    elif row['exception'] == 'AgentTimeoutError' and gpu_wait_voids(waited, start, end):
        # Harbor's time limit is wall-clock: time spent waiting while a stricter job (factory, photos) had the GPU
        # counted against the agent, so this timeout says nothing about the skill (2026-12-14: 886 s of 1800 s)
        row.update({m: None for m in METRICS}, exception=GPU_WAIT_TIMEOUT, reward_valid=False)
    return row


GPU_WAIT_TIMEOUT = 'timed out waiting for the GPU'


def ended_on_cut(trial):
    """True when the agent's last model reply stopped at the output limit (stop reason "length") and the agent then
    settled: a reply cut short ends a Pi run without its work. With Pi's default 16384-token cap this ended 1 run in 6
    (2026-12-15); cells now give Pi the model's whole context, so a cut means the context itself ran out."""
    log = Path(trial) / 'agent' / 'pi.txt'
    try:
        with open(log, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            tail = f.read().decode('utf-8', 'replace')
    except OSError:
        return None
    reasons = re.findall(r'"stopReason":"(\w+)"', tail)
    return reasons[-1] == 'length' if reasons else None


def gpu_wait_voids(waited, start, end):
    """A timeout is the GPU queue's, not the agent's, when the run waited at least a minute and a tenth of its time."""
    return start is not None and end is not None and waited >= max(60.0, 0.1 * (end - start))


def job_dirs(root):
    """Harbor job directories under root (each has a job.log): one per cell (older layout) or one per task."""
    return sorted(p.parent for p in Path(root).rglob('job.log'))


def rows(job_dir, arm, calls=()):
    files = _exposure().assets(Path(job_dir), arm)
    return [row_of(d, arm, calls, files=files) for d in sorted(Path(job_dir).iterdir()) if (d / 'result.json').exists()]


def _per_task(rows_, arm, metric):
    """Per task: the list of this arm's values for the metric (None and failed-to-score trials left out)."""
    out = defaultdict(list)
    for r in rows_:
        value = r.get(metric)
        if r['arm'] == arm and value is not None:
            out[r['task']].append(float(value))
    return out


def _interval(diffs, draws=4000, seed=0):
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(draws))
    return means[int(0.05 * draws)], means[int(0.95 * draws) - 1], sum(m > 0 for m in means) / draws


def paired(rows_, arm, base, metric):
    a, b = _per_task(rows_, arm, metric), _per_task(rows_, base, metric)
    common = sorted(set(a) & set(b))
    if not common:
        return None
    diffs = [statistics.fmean(a[t]) - statistics.fmean(b[t]) for t in common]
    low, high, above = _interval(diffs)
    flips = {'better': sum(d > 0 for d in diffs), 'worse': sum(d < 0 for d in diffs), 'same': sum(d == 0 for d in diffs)}
    return {'tasks': len(common), 'arm_mean': round(statistics.fmean(statistics.fmean(a[t]) for t in common), 4),
            'base_mean': round(statistics.fmean(statistics.fmean(b[t]) for t in common), 4),
            'diff': round(statistics.fmean(diffs), 4), 'low90': round(low, 4), 'high90': round(high, 4),
            'p_above_0': round(above, 3), 'tasks_changed': flips}


def noise_floor(rows_, base, metric='score'):
    """The base arm against itself: per task, mean of the first half of its samples minus the second half. Its 90%
    interval half-width is the change an arm must exceed before a gain counts."""
    per_task = _per_task(rows_, base, metric)
    diffs = []
    for values in per_task.values():
        if len(values) >= 2:
            half = len(values) // 2
            diffs.append(statistics.fmean(values[:half]) - statistics.fmean(values[half:2 * half]))
    if len(diffs) < 3:
        return None
    low, high, _ = _interval(diffs)
    flip = sum(1 for v in per_task.values() if len(set(v)) > 1) / len(per_task)
    return {'tasks': len(diffs), 'halfwidth': round((high - low) / 2, 4), 'tasks_that_vary': round(flip, 3)}


Z = 1.645 + 0.842  # one-sided 5% test (the 90% interval) at 80% power


def resolution(rows_, arm, base, noise=None, target=0.1):
    """What this design can see: the smallest true score gain it detects 4 times in 5 (from the spread of the
    per-task paired differences and the number of tasks, never below the noise floor), and the tasks needed to
    detect a gain of `target` with the same spread."""
    a, b = _per_task(rows_, arm, 'score'), _per_task(rows_, base, 'score')
    common = sorted(set(a) & set(b))
    if len(common) < 3:
        return None
    sd = statistics.stdev(statistics.fmean(a[t]) - statistics.fmean(b[t]) for t in common)
    mde = Z * sd / len(common) ** 0.5
    if noise:
        mde = max(mde, noise['halfwidth'])
    return {'tasks': len(common), 'sd': round(sd, 4), 'min_effect': round(mde, 4),
            'tasks_for_target': max(3, round((Z * sd / target) ** 2 + 0.4999)), 'target': target}


def compare(rows_, arm, base='none'):
    out = {'arm': arm, 'base': base, 'metrics': {m: paired(rows_, arm, base, m) for m in METRICS},
           'noise': noise_floor(rows_, base)}
    score, noise = out['metrics']['score'], out['noise']
    opened = [r['skill_opened'] for r in rows_ if r['arm'] == arm]
    out['resolution'] = resolution(rows_, arm, base, noise)
    base_tasks = _per_task(rows_, base, 'score')
    out['headroom'] = ({'tasks': len(base_tasks), 'below_ceiling': sum(statistics.fmean(v) < 0.95 for v in base_tasks.values())}
                       if base_tasks else None)  # tasks no skill already solves cannot show a gain
    # Historical trajectory proxy only. Forced retries require complete Pi read evidence.
    reads = [r.get('skill_read_verified') for r in rows_ if r['arm'] == arm]
    out['skill_read_unknown'] = sum(not isinstance(v, bool) for v in reads)
    out['skill_read_verified'] = sum(v is True for v in reads)
    out['skill_read_total'] = len(reads)
    out['skill_read_verified_share'] = (sum(reads) / len(reads) if reads and not out['skill_read_unknown'] else None)
    out['skill_opened_share'] = round(sum(opened) / len(opened), 3) if opened else None
    if not score:
        out['verdict'] = 'no data'
    elif noise is None:
        out['verdict'] = 'no noise floor (base needs >= 2 samples on >= 3 tasks)'
    elif score['low90'] > 0 and score['diff'] > noise['halfwidth']:
        out['verdict'] = 'helps'
    elif score['high90'] < 0:
        out['verdict'] = 'hurts'
    else:
        out['verdict'] = 'no evidence'
    return out


def _read_rows(paths):
    out = []
    for path in paths:
        out += [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('pick')
    p.add_argument('suite')
    p.add_argument('--n', type=int, required=True)
    p.add_argument('--split', choices=('search', 'heldout'), default='search')
    p.add_argument('--complexity', default='standard', help='comma list; empty for any')
    p.add_argument('--images', default='python', help='comma list of base images; empty for any')
    r = sub.add_parser('rows')
    r.add_argument('job_dir')
    r.add_argument('--arm', required=True)
    r.add_argument('--calls')
    c = sub.add_parser('compare')
    c.add_argument('rows', nargs='+')
    c.add_argument('--arm', required=True)
    c.add_argument('--base', default='none')
    args = parser.parse_args(argv)
    if args.command == 'pick':
        chosen = pick(tasks_of(args.suite), args.n, args.split,
                      [x for x in args.complexity.split(',') if x] or None, [x for x in args.images.split(',') if x] or None)
        for t in chosen:
            print(t['dir'])  # Harbor matches a local suite's tasks by directory name
    elif args.command == 'rows':
        calls = _read_rows([args.calls]) if args.calls and Path(args.calls).exists() else []
        for job in job_dirs(args.job_dir) or [Path(args.job_dir)]:  # a cell's jobs root, or one job directory
            for row in rows(job, args.arm, calls):
                print(json.dumps(row))
    else:
        print(json.dumps(compare(_read_rows(args.rows), args.arm, args.base), indent=1))


if __name__ == '__main__':
    main()
