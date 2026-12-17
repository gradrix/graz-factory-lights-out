"""Read-only, exploratory Skills Lab inventory. Output belongs in private storage."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean


def fingerprint(path):
    if path.is_file() and not path.is_symlink():
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()


def read(path):
    if fingerprint(path):
        try:
            value = json.loads(path.read_bytes())
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
    return {}


def schedule(root, meta):
    path = Path(meta.get('tasks') or '')
    # Never follow arbitrary absolute paths from a historical cell.
    if path.parent.name == 'lists':
        path = root / 'lists' / path.name
    elif path.parent.parent.name == 'vllm-trial' and path.name == 'task.txt' and path.parent.name.replace('-', '').isdigit():
        path = root.parent / 'vllm-trial' / path.parent.name / path.name
    else:
        return None, None
    digest = fingerprint(path)
    names = path.read_text().splitlines() if digest else []
    k = meta.get('k')
    if names and len(set(names)) == len(names) and all(names) and type(k) is int and k > 0:
        return set(names), digest
    return None, digest


def audit(root, cell):
    files = {f: fingerprint(cell / f) for f in (
        'cell.json', 'inputs.json', 'rows.jsonl', 'trace-index.json', 'calls.jsonl')}
    meta, inputs = read(cell / 'cell.json'), read(cell / 'inputs.json')
    tasks, files['schedule'] = schedule(root, meta)
    k = meta.get('k')
    arm = meta.get('arm')
    issues = Counter()
    unique, conflicts = {}, set()
    lines = (cell / 'rows.jsonl').read_bytes().splitlines() if files['rows.jsonl'] else []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        trial = row.get('trial') if isinstance(row, dict) else None
        if not isinstance(trial, str) or not trial:
            issues['unidentified'] += 1
        elif trial in unique:
            issues['duplicates'] += 1
            if row != unique[trial]:
                conflicts.add(trial)
        else:
            unique[trial] = row

    grouped = defaultdict(list)
    for trial, row in unique.items():
        name = row.get('task')
        task = name.split('/')[-1] if isinstance(name, str) else None
        if trial in conflicts:
            issues['conflict'] += 1
        elif not tasks or task not in tasks or not arm or row.get('arm') != arm:
            issues['unmatched'] += 1
        else:
            grouped[task].append(row)

    valid = []
    missing = None
    if tasks:
        missing = sum(max(0, k - len(grouped[t])) for t in tasks)
        for group in grouped.values():
            if len(group) > k:
                issues['ambiguous_repeats'] += len(group)
                continue
            for row in group:
                score = row.get('score')
                if (row.get('reward_valid') is not True or type(score) not in (int, float)
                        or not 0 <= score <= 1 or type(row.get('passed')) is not bool):
                    issues['invalid_reward'] += 1
                else:
                    valid.append(row)
    scheduled = len(tasks) * k if tasks else None
    complete = scheduled == len(valid) == len(unique) and not issues['unidentified']
    scores = [[r['score'] for r in group] for group in grouped.values()] if complete else []
    return dict(files=files, arm=arm, code=meta.get('code'), protocol=inputs.get('protocol'),
                revision=inputs.get('revision'), provenance='recorded' if inputs else 'missing inputs',
                disposition='exploratory' if complete else 'incomplete or unknown',
                scheduled=scheduled, rows=len(lines), attempts=len(unique), missing=missing,
                duplicates=issues['duplicates'], unidentified=issues['unidentified'],
                valid=len(valid), invalid=len(unique)-len(valid), issues=dict(issues),
                failed=sum(not r['passed'] for r in valid),
                proxy_requests=sum(r.get('skill_opened') is True for r in valid),
                proxy_known=sum(type(r.get('skill_opened')) is bool for r in valid),
                mean=fmean(map(fmean, scores)) if complete else None,
                # Within-task file order, not a reconstruction of wall-clock order.
                positions=list(map(fmean, zip(*scores))) if complete else None,
                varying=sum(len(set(s)) > 1 for s in scores) if complete else None)


def census(root):
    root = root.resolve()
    cells = {p.name: audit(root, p) for p in sorted((root / 'runs').iterdir())
             if p.is_dir() and not p.is_symlink()}
    keys = 'scheduled rows attempts valid invalid failed duplicates unidentified missing'.split()
    totals = {key: sum(c[key] or 0 for c in cells.values()) for key in keys}
    totals['unknown_schedules'] = sum(c['scheduled'] is None for c in cells.values())
    return dict(cells=cells, totals=totals, experiments={
        p.stem: fingerprint(p) for p in sorted((root / 'experiments').glob('*.json'))})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    print(json.dumps(census(parser.parse_args().root), sort_keys=True, allow_nan=False))
