"""Private aggregate shared by the lab and the dashboard observer. No task text."""
import json
import math
import re
import time

COUNTS = ('planned', 'finished', 'valid', 'excluded', 'missing', 'matched', 'tasks', 'families')
INTERVALS = ('quality', 'pass_delta', 'saving')


def export(report, old, new, at):
    return dict(schema=1, old=old, new=new, at=at, verdict=report.verdict,
                **{k: getattr(report, k) for k in COUNTS + INTERVALS},
                tokens_per_success=[v['tokens_per_success'] for v in report.costs])


def _finite(x):
    return type(x) in (float, int) and math.isfinite(x)


def _unique(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError('duplicate field')
    return values


def load(root, now=None):
    """Reject partial, contradictory or stale reports before either consumer sees metrics."""
    path = root / 'validity.json'
    invalid = {'status': 'invalid'}
    try:
        if path.is_symlink():
            return invalid
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > 16384:
            return invalid
        data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if not isinstance(data, dict) or data['schema'] != 1 or data['verdict'] != 'inconclusive':
            return invalid
        if not all(re.fullmatch('[a-f0-9]{40}', data[k]) for k in ('old', 'new')):
            return invalid
        if not _finite(data['at']):
            return invalid
        if not 0 <= (time.time() if now is None else now) - data['at'] <= 86400:
            return {'status': 'stale'}
        if not all(type(data[k]) is int and 0 <= data[k] <= 10**8 for k in COUNTS):
            return invalid
        if (not data['planned'] or data['planned'] % 2
                or data['finished'] + data['missing'] != data['planned']
                or data['valid'] + data['excluded'] != data['finished']
                or not data['families'] <= data['tasks'] <= data['matched'] <= data['valid']//2
                or len({bool(data[k]) for k in ('families','tasks','matched')}) != 1):
            return invalid
        for key in INTERVALS:
            value = data[key]
            if key != 'saving' and bool(data['matched']) != (value is not None):
                return invalid
            if value is not None and (type(value) is not list or len(value) != 3
                    or not all(_finite(x) and x <= 1 and (key == 'saving' or x >= -1) for x in value)
                    or value[1] > value[2]):
                return invalid
        costs = data['tokens_per_success']
        if (type(costs) is not list or len(costs) != 2
                or any(x is not None and (not _finite(x) or x < 0) for x in costs)
                or data['saving'] is not None and not all(costs)):
            return invalid
        fields = COUNTS + INTERVALS + ('at', 'old', 'new', 'verdict', 'tokens_per_success')
        return dict(status='exploratory', **{k: data[k] for k in fields})
    except (OSError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
        return invalid
