"""Exploratory paired analysis of two prespecified arms. Never grants release authority."""
import itertools
import math
import random
from collections import defaultdict
from dataclasses import dataclass
from statistics import fmean

Interval = tuple[float, float, float]
METERS = ('tokens', 'active', 'wall', 'queue', 'pause')


@dataclass(frozen=True)
class Report:
    planned: int
    finished: int
    valid: int
    excluded: int
    missing: int
    matched: int
    tasks: int
    families: int
    quality: Interval | None
    pass_delta: Interval | None
    saving: Interval | None
    p_value: float | None
    wtl: tuple[int, int, int]
    sensitivity: tuple[float, float]
    outcomes: dict
    costs: tuple[dict, dict]
    reason: str
    verdict: str = 'inconclusive'


def holm(values):
    """Return adjusted p-values in input order. Include all planned contrasts."""
    if any(not 0 <= p <= 1 for p in values):
        raise ValueError('invalid p-value')
    result = [0.] * len(values)
    prev = 0.
    for rank, i in enumerate(sorted(range(len(values)), key=values.__getitem__)):
        prev = result[i] = min(1., max(prev, (len(values)-rank)*values[i]))
    return result


def _randomization(totals, rng):
    n = len(totals)
    target = abs(math.fsum(totals))
    if n <= 15:
        signs = itertools.product((-1, 1), repeat=n)
        hits, count = 0, 2**n
    else:
        signs = (rng.choices((-1, 1), k=n) for _ in range(10000))
        hits, count = 1, 10001
    for draw in signs:
        hits += abs(math.fsum(a*b for a, b in zip(totals, draw))) >= target
    return hits / count


def _cost(rows, complete):
    result = {}
    for meter in METERS:
        values = [r.get(meter) for r in rows]
        if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v < 0)
               for v in values):
            raise ValueError('invalid usage')
        result[meter] = sum(values) if values and None not in values else None
    wins = sum(r['valid'] and r['passed'] for r in rows)
    result['successes'] = wins
    result['tokens_per_success'] = (result['tokens']/wins if complete and wins
                                    and result['tokens'] is not None else None)
    return result


def _index(rows, plan=None):
    records = {}
    for row in rows:
        t, r, a = row['task'], row['repeat'], row['arm']
        key = (t, r, a)
        if (not isinstance(t, str) or not t or not isinstance(row['family'], str) or not row['family']
                or type(r) is not int or r < 0 or type(a) is not int or a not in (0, 1)
                or key in records):
            raise ValueError('duplicate or malformed slot')
        if plan is not None:
            if key not in plan or plan[key]['family'] != row['family']:
                raise ValueError('unplanned observation')
            if type(row['valid']) is not bool or row['valid'] and (
                    type(row['passed']) is not bool or type(row['score']) not in (int, float)
                    or not 0 <= row['score'] <= 1):
                raise ValueError('invalid endpoint')
        records[key] = row
    return records


def analyze(plan, observations, seed=84):
    """Use matched repeats within tasks. Intervals are point, low, high.

    Input slots identify task, independent family, repeat and arm (0 control, 1 treatment).
    The caller must enforce protocol/input hashes and one terminal receipt per slot.
    """
    planned = _index(plan)
    if not planned:
        raise ValueError('empty design')
    rows = _index(observations, planned)
    valid = {k: v for k, v in rows.items() if v['valid']}
    complete = len(valid) == len(planned)
    costs = tuple(_cost([v for k, v in rows.items() if k[2] == a], complete) for a in range(2))
    families, pairs, bounds = {}, defaultdict(list), defaultdict(list)
    for (task, repeat, arm), record in sorted(planned.items()):
        if families.setdefault(task, record['family']) != record['family']:
            raise ValueError('family changed within task')
        if (task, repeat, 1-arm) not in planned:
            raise ValueError('missing planned partner')
        if arm:
            continue
        left, right = (valid.get((task, repeat, a)) for a in range(2))
        if left and right:
            diff = right['score'] - left['score']
            pairs[task].append((diff, int(right['passed'])-int(left['passed'])))
            bounds[task].append((diff, diff))
        else:
            bounds[task].append((-1., 1.))
    sensitivity = tuple(fmean(fmean(v[i] for v in group) for group in bounds.values()) for i in range(2))
    outcomes = {t: tuple(map(fmean, zip(*group))) for t, group in pairs.items()}
    clusters = defaultdict(list)
    for task in outcomes:
        clusters[families[task]].append(task)
    deltas = [v[0] for v in outcomes.values()]
    wtl = (sum(x > 0 for x in deltas), deltas.count(0), sum(x < 0 for x in deltas))
    p = quality = binary = saving = None
    if clusters:
        # Keep each family intact on every draw, retaining equal weight per task.
        totals = []
        costs_ok = all(c['tokens_per_success'] for c in costs)
        for group in clusters.values():
            values = [len(group), *(math.fsum(outcomes[t][i] for t in group) for i in range(2))]
            if costs_ok:
                for arm in range(2):
                    sample = [v for k, v in valid.items() if k[0] in group and k[2] == arm]
                    values.extend((sum(v['tokens'] for v in sample), sum(v['passed'] for v in sample)))
            totals.append(values)
        p = _randomization([v[1] for v in totals], random.Random(seed))
        rng = random.Random(seed)

        def metrics(sample):
            n, grade, passes, *usage = map(sum, zip(*sample))
            reduction = None
            if usage and all(usage):
                x, a, y, b = usage
                reduction = 1 - (y/b)/(x/a)
            return grade/n, passes/n, reduction

        point = metrics(totals)
        draws = [metrics(rng.choices(totals, k=len(totals))) for _ in range(10000)]

        def interval(i):
            values = [d[i] for d in draws]
            if None in values:
                return None
            values.sort()
            return point[i], values[249], values[9749]

        quality, binary, saving = map(interval, range(3))
    reason = ('missing or invalid partners' if not complete else
              'few independent families' if len(clusters) < 10 else
              'screen only, independent confirmation required')
    return Report(len(planned), len(rows), len(valid), len(rows)-len(valid), len(planned)-len(rows),
                  sum(map(len, pairs.values())), len(outcomes), len(clusters), quality, binary,
                  saving, p, wtl, sensitivity, outcomes, costs, reason)
