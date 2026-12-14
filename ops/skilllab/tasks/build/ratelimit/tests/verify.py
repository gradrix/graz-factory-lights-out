"""Hidden checks of the rate limiting task: imports /workspace/ratelimit.py with a controlled clock."""
import importlib.util, json, math, os, threading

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


def _near(a, b):
    assert abs(a - b) < 1e-6, f'{a!r} != {b!r}'


try:
    spec = importlib.util.spec_from_file_location('ratelimit', '/workspace/ratelimit.py')
    R = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(R)
except Exception as e:  # noqa: BLE001
    print('LOAD', repr(e)[:300])
    R = None


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def raises(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('no ValueError')


def bucket(rate=2, cap=5):
    c = Clock()
    return R.TokenBucket(rate, cap, clock=c), c


group('bucket')


def _full_then_empty():
    b, c = bucket()
    _eq([b.allow('a') for _ in range(6)], [True] * 5 + [False])
    _near(b.remaining('a'), 0)


def _refill():
    b, c = bucket()
    for _ in range(5):
        b.allow('a')
    c.t += 1.25
    _near(b.remaining('a'), 2.5)
    _eq(b.allow('a', 2), True); _eq(b.allow('a'), False)
    c.t += 100
    _near(b.remaining('a'), 5)


def _keys():
    b, c = bucket()
    for _ in range(5):
        b.allow('a')
    _eq(b.allow('b'), True); _near(b.remaining('b'), 4)


def _cost():
    b, c = bucket()
    _eq(b.allow('a', 3), True); _eq(b.allow('a', 3), False); _near(b.remaining('a'), 2)
    _eq(b.allow('a', 1.5), True); _near(b.remaining('a'), 0.5)


check('starts full, refuses when empty', _full_then_empty)
check('refills at the rate, never above capacity', _refill)
check('keys are independent', _keys)
check('costs, fractional too; a refused call takes nothing', _cost)

group('retry')


def _retry():
    b, c = bucket()
    _eq(b.retry_after('a'), 0)
    for _ in range(5):
        b.allow('a')
    _near(b.retry_after('a'), 0.5); _near(b.retry_after('a', 3), 1.5)
    _near(b.remaining('a'), 0)
    c.t += 0.5
    _eq(b.allow('a'), True)


def _window_retry():
    c = Clock()
    w = R.SlidingWindow(2, 10, clock=c)
    _eq(w.retry_after('k'), 0)
    w.allow('k'); c.t += 3; w.allow('k')
    _near(w.retry_after('k'), 7)
    c.t += 7
    _eq(w.retry_after('k'), 0); _eq(w.allow('k'), True)


check('bucket retry_after and it takes nothing', _retry)
check('window retry_after', _window_retry)

group('window')


def _window():
    c = Clock()
    w = R.SlidingWindow(3, 60, clock=c)
    _eq([w.allow('u') for _ in range(4)], [True, True, True, False])
    c.t += 59.9
    _eq(w.allow('u'), False)
    c.t += 0.1
    _eq(w.allow('u'), True)
    _eq(w.allow('u'), True); _eq(w.allow('u'), True); _eq(w.allow('u'), False)


def _sliding():
    c = Clock()
    w = R.SlidingWindow(2, 10, clock=c)
    w.allow('u'); c.t += 6; w.allow('u'); c.t += 5
    _eq(w.allow('u'), True)
    _eq(w.allow('u'), False)
    c.t = 1015.9
    _eq(w.allow('u'), False)
    c.t = 1016
    _eq(w.allow('u'), True)


def _refused_not_recorded():
    c = Clock()
    w = R.SlidingWindow(1, 10, clock=c)
    w.allow('u')
    for _ in range(5):
        c.t += 1; w.allow('u')
    c.t = 1010
    _eq(w.allow('u'), True)


check('at most limit per window; an event exactly window ago no longer counts', _window)
check('the window slides (it is not a fixed bucket of time)', _sliding)
check('refused calls are not recorded', _refused_not_recorded)

group('validation')
check('bad rate or capacity', lambda: [raises(lambda a=a: R.TokenBucket(*a)) for a in [(0, 5), (-1, 5), (1, 0), ('1', 5), (float('nan'), 5)]])
check('bad cost', lambda: (lambda b: [raises(lambda v=v: b.allow('a', v)) for v in (0, -1, 6)])(bucket()[0]))
check('bad limit or window', lambda: [raises(lambda a=a: R.SlidingWindow(*a)) for a in [(0, 10), (2.5, 10), (3, 0), (3, -2)]])
check('valid values work', lambda: (R.TokenBucket(0.5, 1.5), R.SlidingWindow(1, 0.25)))

group('memory')


def _bucket_forgets():
    b, c = bucket()
    for k in range(100):
        b.allow(f'k{k}')
    _eq(b.tracked(), 100)
    c.t += 0.25
    b.allow('k0')
    c.t += 0.3
    _eq(b.tracked(), 1)
    c.t += 10
    _eq(b.tracked(), 0)
    _near(b.remaining('k0'), 5)


def _window_forgets():
    c = Clock()
    w = R.SlidingWindow(5, 10, clock=c)
    for k in range(50):
        w.allow(f'k{k}')
    c.t += 5; w.allow('k0')
    _eq(w.tracked(), 50)
    c.t += 5
    _eq(w.tracked(), 1)
    c.t += 5
    _eq(w.tracked(), 0)


check('the bucket forgets keys that refilled', _bucket_forgets)
check('the window forgets keys without recent events', _window_forgets)

group('threads')


def _threads(make):
    lim = make()
    out = []
    lock = threading.Lock()
    start = threading.Event()

    def work():
        start.wait()
        r = lim.allow('shared')
        with lock:
            out.append(r)
    ts = [threading.Thread(target=work) for _ in range(100)]
    [t.start() for t in ts]
    start.set()
    [t.join() for t in ts]
    _eq(out.count(True), 50)


def _slow_clock():
    # A clock that yields to other threads makes races visible.
    import time as _t
    c = Clock()

    def tick():
        _t.sleep(0)
        return c.t
    return tick


check('100 threads on a bucket of 50: exactly 50 allowed', lambda: _threads(lambda: R.TokenBucket(0.001, 50, clock=_slow_clock())))
check('100 threads on a window of 50: exactly 50 allowed', lambda: _threads(lambda: R.SlidingWindow(50, 60, clock=_slow_clock())))

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
