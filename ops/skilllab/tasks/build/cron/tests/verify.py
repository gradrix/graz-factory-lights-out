"""Hidden checks of the cron task: imports /workspace/cronnext.py."""
import importlib.util, json, os
from datetime import datetime as D

results, current = {}, None


def group(name):
    global current
    current = name
    results.setdefault(name, [0, 0])


def check(label, fn):
    r = results[current]
    r[1] += 1
    try:
        fn()
        r[0] += 1
        print('PASS', current, '-', label)
    except Exception as e:  # noqa: BLE001 - every failure is a failed check
        print('FAIL', current, '-', label, '-', repr(e)[:400])


def _eq(a, b):
    assert a == b, f'{a!r} != {b!r}'


try:
    spec = importlib.util.spec_from_file_location('cronnext', '/workspace/cronnext.py')
    C = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(C)
except Exception as e:  # noqa: BLE001
    print('LOAD', repr(e)[:300])
    C = None

S = D(2026, 12, 14, 10, 7, 30)  # a Monday


def runs(expr, n=1, start=S):
    return C.next_runs(expr, start, n)


def invalid(expr):
    assert C.next_runs('* * * * *', S, 1), 'the module must work'
    try:
        C.parse(expr)
    except ValueError:
        return
    raise AssertionError(f'{expr!r} accepted')


group('basics')
check('every minute: strictly after start, seconds 0', lambda: _eq(runs('* * * * *', 3), [D(2026, 12, 14, 10, 8), D(2026, 12, 14, 10, 9), D(2026, 12, 14, 10, 10)]))
check('a start exactly on a run time is not included', lambda: _eq(runs('30 10 * * *', 1, D(2026, 12, 14, 10, 30)), [D(2026, 12, 15, 10, 30)]))
check('fixed minute and hour', lambda: _eq(runs('15 9 * * *', 2), [D(2026, 12, 15, 9, 15), D(2026, 12, 16, 9, 15)]))
check('lists and ranges', lambda: _eq(runs('0,30 9-10 * * *', 4), [D(2026, 12, 14, 10, 30), D(2026, 12, 15, 9, 0), D(2026, 12, 15, 9, 30), D(2026, 12, 15, 10, 0)]))
check('steps', lambda: (_eq(runs('*/20 * * * *', 3), [D(2026, 12, 14, 10, 20), D(2026, 12, 14, 10, 40), D(2026, 12, 14, 11, 0)]),
                        _eq(runs('10-40/15 11 * * *', 3), [D(2026, 12, 14, 11, 10), D(2026, 12, 14, 11, 25), D(2026, 12, 14, 11, 40)])))

group('calendar')
check('month and year rollover', lambda: _eq(runs('0 0 1 * *', 2), [D(2027, 1, 1), D(2027, 2, 1)]))
check('the 31st skips short months', lambda: _eq(runs('0 12 31 * *', 3), [D(2026, 12, 31, 12), D(2027, 1, 31, 12), D(2027, 3, 31, 12)]))
check('29 February waits for a leap year', lambda: _eq(runs('0 0 29 2 *'), [D(2028, 2, 29)]))
check('month names and ranges', lambda: _eq(runs('0 6 1 mar-may *', 3), [D(2027, 3, 1, 6), D(2027, 4, 1, 6), D(2027, 5, 1, 6)]))

group('weekdays')
check('weekdays by number and name', lambda: (_eq(runs('0 9 * * 1-5', 3), [D(2026, 12, 15, 9), D(2026, 12, 16, 9), D(2026, 12, 17, 9)]),
                                             _eq(runs('0 9 * * Sat,SUN', 2), [D(2026, 12, 19, 9), D(2026, 12, 20, 9)])))
check('7 is Sunday like 0', lambda: (_eq(runs('0 0 * * 7'), [D(2026, 12, 20)]), _eq(runs('0 0 * * 0'), [D(2026, 12, 20)])))
check('day of month OR day of week when both are set', lambda: _eq(runs('0 9 1 * MON', 4), [
    D(2026, 12, 21, 9), D(2026, 12, 28, 9), D(2027, 1, 1, 9), D(2027, 1, 4, 9)]))
check('only day of week when day of month is *', lambda: _eq(runs('0 0 * * FRI', 2), [D(2026, 12, 18), D(2026, 12, 25)]))
check('only day of month when day of week is *', lambda: _eq(runs('0 0 13 * *', 2), [D(2027, 1, 13), D(2027, 2, 13)]))

group('shortcuts')
check('@hourly, @daily, @weekly, @monthly, @yearly', lambda: _eq([runs(m)[0] for m in ['@hourly', '@daily', '@weekly', '@monthly', '@yearly']], [
    D(2026, 12, 14, 11), D(2026, 12, 15), D(2026, 12, 20), D(2027, 1, 1), D(2027, 1, 1)]))
check('an unknown shortcut is invalid', lambda: invalid('@sometimes'))

group('invalid')
for bad in ['* * * *', '* * * * * *', '60 * * * *', '* 24 * * *', '* * 0 * *', '* * * 13 *', '* * * * 8', '5-1 * * * *',
            '*/0 * * * *', '* * * FOO *', 'a * * * *', '1,,2 * * * *', '-1 * * * *', '* * * * MON-']:
    check(f'{bad!r} raises ValueError', lambda b=bad: invalid(b))


def _never():
    assert runs('* * * * *'), 'the module must work'
    try:
        runs('0 0 30 2 *')
    except ValueError:
        return
    raise AssertionError('no ValueError')


check('a schedule that never runs raises ValueError', _never)


reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
