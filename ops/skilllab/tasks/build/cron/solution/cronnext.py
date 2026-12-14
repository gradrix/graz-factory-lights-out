import re
from datetime import datetime, timedelta

MONTHS = {m: i for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split(), start=1)}
DAYS = {d: i for i, d in enumerate('SUN MON TUE WED THU FRI SAT'.split())}
FIELDS = [(0, 59, {}), (0, 23, {}), (1, 31, {}), (1, 12, MONTHS), (0, 7, DAYS)]
MACROS = {'@yearly': '0 0 1 1 *', '@annually': '0 0 1 1 *', '@monthly': '0 0 1 * *', '@weekly': '0 0 * * 0',
          '@daily': '0 0 * * *', '@midnight': '0 0 * * *', '@hourly': '0 * * * *'}


def _value(text, lo, hi, names):
    t = text.upper()
    if t in names:
        return names[t]
    if not re.fullmatch(r'\d+', text):
        raise ValueError(f'not a value: {text!r}')
    v = int(text)
    if not lo <= v <= hi:
        raise ValueError(f'{v} is outside {lo}-{hi}')
    return v


def _field(text, lo, hi, names):
    out = set()
    for part in text.split(','):
        m = re.fullmatch(r'([^/]+)(?:/(\d+))?', part)
        if not m:
            raise ValueError(f'bad part {part!r}')
        base, step = m.group(1), m.group(2)
        step = int(step) if step is not None else 1
        if step == 0:
            raise ValueError('a step of 0')
        if base == '*':
            a, b = lo, hi
        elif '-' in base:
            x, y = base.split('-', 1)
            a, b = _value(x, lo, hi, names), _value(y, lo, hi, names)
            if a > b:
                raise ValueError(f'range {base} runs backwards')
        else:
            a = _value(base, lo, hi, names)
            b = hi if m.group(2) is not None else a
        out.update(range(a, b + 1, step))
    return out


def parse(expr):
    expr = MACROS.get(expr.strip().lower(), expr) if expr.strip().startswith('@') else expr
    if expr.strip().startswith('@'):
        raise ValueError(f'unknown shortcut {expr!r}')
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError('an expression has 5 fields')
    sets = [_field(p, lo, hi, names) for p, (lo, hi, names) in zip(parts, FIELDS)]
    if 7 in sets[4]:
        sets[4] = (sets[4] - {7}) | {0}
    return sets, parts[2] != '*', parts[4] != '*'


def next_runs(expr, start, count=1):
    (mins, hours, doms, months, dows), dom_r, dow_r = parse(expr)

    def day_ok(d):
        a, b = d.day in doms, (d.isoweekday() % 7) in dows
        return (a or b) if dom_r and dow_r else (a if dom_r else b if dow_r else True)
    t = start.replace(second=0, microsecond=0) + timedelta(minutes=1)
    out, limit = [], start + timedelta(days=366 * 5)
    while len(out) < count:
        if t > limit:
            raise ValueError('the schedule never runs')
        if t.month not in months:
            t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
            continue
        if not day_ok(t):
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if t.hour not in hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
            continue
        if t.minute not in mins:
            t += timedelta(minutes=1)
            continue
        out.append(t)
        t += timedelta(minutes=1)
    return out
