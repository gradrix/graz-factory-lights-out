"""Paired screens. A slot is a task and repeat. Only families are independent."""
from collections import defaultdict
import math
import random
from statistics import mean

DRAWS = 10_000
SEED = 85


def _intervals(groups):
    """Resample family totals and task counts together to preserve task weighting."""
    if len(groups) < 2:
        return (None,) * 4
    rng = random.Random(SEED)
    passes, scores = [], []
    for _ in range(DRAWS):
        n = p = s = 0
        for size, accepted, grade in rng.choices(groups, k=len(groups)):
            n += size
            p += accepted
            s += grade
        passes.append(p / n)
        scores.append(s / n)
    passes.sort()
    scores.sort()
    return passes[249], passes[9750], scores[249], scores[9750]


def _number(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def _slot(task, family, repeat, families):
    if not all(isinstance(s, str) and s.strip() for s in (task, family)):
        raise ValueError('missing task or family')
    if families.setdefault(task, family) != family:
        raise ValueError('inconsistent task family')
    if type(repeat) is not int or repeat < 0:
        raise ValueError('invalid repeat')
    return task, repeat


def compare(rows, baseline, candidate, *, planned=None):
    """Pass and grade deltas are candidate minus baseline. Supply frozen
    (task, family, repeat) triples to detect slots missing on both arms.
    """
    if baseline == candidate:
        raise ValueError('distinct arm labels required')
    families, slots = {}, {}
    if planned is not None:
        for triple in planned:
            key = _slot(*triple, families)
            if key in slots:
                raise ValueError('duplicate planned slot')
            slots[key] = {}
    for row in rows:
        arm = row['arm']
        if arm not in (baseline, candidate):
            continue
        key = _slot(row['task'], row['family'], row['repeat'], families)
        if planned is not None and key not in slots:
            raise ValueError('unplanned slot')
        slot = slots.setdefault(key, {})
        if arm in slot:
            raise ValueError('duplicate observation')
        if type(row['valid']) is not bool or type(row['critical']) is not bool:
            raise ValueError('invalid status')
        if row['valid'] and (type(row['passed']) is not bool or
                             not _number(row['score']) or row['score'] > 1):
            raise ValueError('invalid outcome')
        if row['seconds'] is not None and not _number(row['seconds']):
            raise ValueError('invalid duration')
        slot[arm] = row

    times = defaultdict(list)
    spreads = {"seconds": [], "tokens": [], "score": []}
    matched = defaultdict(list)
    wins = losses = missing = invalid = critical = 0
    for (task, repeat), slot in sorted(slots.items()):
        critical += int(candidate in slot and slot[candidate]['critical'])
        if len(slot) < 2:
            missing += 1
        elif not all(row['valid'] for row in slot.values()):
            invalid += 1
        else:
            a, b = slot[baseline], slot[candidate]
            if None not in (a["seconds"], b["seconds"]):
                times[task].append(a["seconds"] - b["seconds"])
            for metric, values in spreads.items():
                if _number(a.get(metric)) and _number(b.get(metric)):
                    values.append(b[metric] - a[metric])
            d = b['passed'] - a['passed']
            wins += d > 0
            losses += d < 0
            matched[task].append((d, b['score'] - a['score']))

    by_family = defaultdict(list)
    tasks = {}
    for task, outcomes in matched.items():
        d, grade = map(mean, zip(*outcomes))
        tasks[task] = dict(family=families[task], repeats=len(outcomes), delta=d, score_delta=grade)
        tasks[task]["seconds_saved"] = mean(times[task]) if len(times[task]) == len(outcomes) else None
        by_family[families[task]].append((d, grade))
    groups = [(len(v), *map(sum, zip(*v))) for v in by_family.values()]
    low, high, score_low, score_high = _intervals(groups)
    n = len(tasks)
    pairs = len(slots) - missing - invalid
    arms = {arm: _summary(slots, arm, planned is not None) for arm in (baseline, candidate)}
    a, b = arms[baseline]["seconds"], arms[candidate]["seconds"]
    ranges = {k + "_range": [min(v), max(v)] if v else None for k, v in spreads.items()}
    return dict(baseline=baseline, candidate=candidate, pairs=pairs, missing=missing,
                arms=arms, **ranges, savings=1-b/a if a and b is not None and pairs == len(slots) else None,
                coverage={k: len(v) for k, v in spreads.items()},
                invalid=invalid, planned=len(slots) if planned is not None else None,
                wins=wins, losses=losses, ties=pairs-wins-losses, critical=critical,
                tasks=tasks, families=len(groups), seed=SEED, draws=DRAWS, confidence=.95,
                delta=sum(g[1] for g in groups)/n if n else None, low=low, high=high,
                score_delta=sum(g[2] for g in groups)/n if n else None,
                score_low=score_low, score_high=score_high,
                verdict='reject' if critical else 'inconclusive')


def _summary(slots, arm, planned):
    rows = [slot[arm] for slot in slots.values() if arm in slot]
    valid = [r for r in rows if r['valid']]
    accepted = sum(r['passed'] for r in valid)
    times = [r['seconds'] for r in rows if r['seconds'] is not None]
    total = math.fsum(times) if rows and len(times) == len(rows) else None
    return dict(finished=len(rows), valid=len(valid), invalid=len(rows)-len(valid),
                accepted=accepted, seconds=total,
                seconds_per_success=total/accepted if accepted and total is not None else None,
                all_assigned_rate=accepted/len(slots) if planned and slots else None)


def aa(rows, first, second, *, planned=None):
    """Two distinct labels for the same configuration. Always diagnostic."""
    r = compare(rows, first, second, planned=planned)
    r['flip_rate'] = (r['wins'] + r['losses']) / r['pairs'] if r['pairs'] else None
    r['verdict'] = 'diagnostic'
    return r


def holm(pvalues):
    """Holm adjusted p-values in original hypothesis order."""
    adjusted = [0.] * len(pvalues)
    largest = 0.
    for rank, i in enumerate(sorted(range(len(pvalues)), key=pvalues.__getitem__)):
        if not 0 <= pvalues[i] <= 1:
            raise ValueError('invalid p-value')
        largest = max(largest, min(1., (len(pvalues)-rank)*pvalues[i]))
        adjusted[i] = largest
    return adjusted


def _pvalue(tasks, field, margin=0):
    """One-sided family sign randomization, symmetric null at margin."""
    totals = defaultdict(float)
    for task in tasks.values():
        totals[task['family']] += task[field] - margin
    effects = list(totals.values())
    observed = math.fsum(effects)
    rng = random.Random(SEED)
    hits = 0
    for _ in range(DRAWS):
        statistic = math.fsum(x if rng.getrandbits(1) else -x for x in effects)
        hits += statistic >= observed
    return (hits + 1)/(DRAWS + 1)


def confirm(contrasts, *, planned_tests, transfer_verified, power_adequate):
    """Grade frozen confirmation runs only. Map each registered name to
    (compare result, 'quality' or 'seconds'). External checks certify transfer
    and power. Qualification is statistical evidence only, never publication.
    """
    if set(contrasts) != set(planned_tests) or len(contrasts) != len(planned_tests):
        raise ValueError('expected every planned contrast exactly once')
    results = {}
    for name, (r, metric) in contrasts.items():
        if metric not in ('quality', 'seconds'):
            raise ValueError('unknown hypothesis')
        verdict = r['verdict']
        result = results[name] = dict(verdict=verdict, p=1., threshold_met=False)
        if (r.get('safety_assessed', True) is not True or verdict != 'inconclusive' or not r['planned'] or r['planned'] != r['pairs']
                or r['families'] < 2 or any(t['repeats'] < 2 for t in r['tasks'].values())):
            continue
        # Require binary acceptance to clear the same two-point noninferiority
        # margin even when partial credit or elapsed time improves.
        if r["low"] <= -.02:
            continue
        tasks = r['tasks']
        if metric == 'quality':
            result.update(p=_pvalue(tasks, 'score_delta'),
                          threshold_met=r['score_delta'] >= .05 - 1e-12 and r['score_low'] > 0)
        elif r['savings'] is not None:
            # Both quality noninferiority and faster execution must hold.
            p = max(_pvalue(tasks, 'score_delta', -.02), _pvalue(tasks, 'seconds_saved'))
            result.update(p=p, threshold_met=r['savings'] > .15 + 1e-12 and r['score_low'] > -.02)

    adjusted = holm([result['p'] for result in results.values()])
    for result, p in zip(results.values(), adjusted):
        result['adjusted_p'] = p
        if transfer_verified is True and power_adequate is True and result['threshold_met'] and p <= .05:
            result['verdict'] = 'qualified'
    return results
