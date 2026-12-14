"""Hidden checks of the log report task: runs /workspace/logreport.py on prepared logs."""
import json, os, subprocess, tempfile

TOOL = '/workspace/logreport.py'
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


def run(text, *args, path=None):
    if path is None:
        with tempfile.NamedTemporaryFile('w', suffix='.log', delete=False) as f:
            f.write(text)
        path = f.name
    p = subprocess.run(['python3', TOOL, path, *args], capture_output=True, text=True, timeout=60)
    return p


def out(text, *args):
    p = run(text, *args)
    _eq(p.returncode, 0)
    return json.loads(p.stdout)


def line(ip='10.0.0.1', t='14/Dec/2026:10:00:00 +0000', req='GET / HTTP/1.1', status=200, size='100', rt='0.010'):
    return f'{ip} - - [{t}] "{req}" {status} {size} "-" "agent/1.0" {rt}\n'


SAMPLE = (line(t='14/Dec/2026:10:00:01 +0200', req='GET /index.html HTTP/1.1', size='5120', rt='0.012')
          + line(t='14/Dec/2026:10:00:02 +0200', req='GET /static/app.js?v=3 HTTP/1.1', status=304, size='-', rt='0.002')
          + line(t='14/Dec/2026:10:00:59 +0200', req='POST /api/login HTTP/1.1', status=401, size='87', rt='0.140')
          + line(t='14/Dec/2026:10:01:03 +0200', req='POST /api/login HTTP/1.1', size='512', rt='0.155')
          + 'this line is not a log entry\n'
          + line(t='14/Dec/2026:10:01:30 +0200', req='GET /api/orders?page=2 HTTP/2.0', status=502, size='0', rt='2.501'))

group('counts')
check('the example of the instructions', lambda: _eq(out(SAMPLE), {
    'requests': 5, 'malformed': 1, 'status': {'2xx': 2, '3xx': 1, '4xx': 1, '5xx': 1}, 'error_rate': 0.2, 'bytes': 5719,
    'latency_ms': {'p50': 140, 'p95': 2501, 'max': 2501},
    'top_paths': [{'path': '/api/login', 'count': 2}, {'path': '/api/orders', 'count': 1}, {'path': '/index.html', 'count': 1},
                  {'path': '/static/app.js', 'count': 1}],
    'busiest_minute': '2026-12-14T08:00Z'}))
check('status classes; odd statuses count only as requests', lambda: (lambda o: (
    _eq(o['status'], {'2xx': 1, '3xx': 0, '4xx': 0, '5xx': 2}), _eq(o['requests'], 4), _eq(o['error_rate'], 0.5)))(
    out(line(status=200) + line(status=500) + line(status=599) + line(status=999))))
check('error rate rounds to 4 decimals', lambda: _eq(out(line(status=503) + line() + line())['error_rate'], 0.3333))
check('bytes: dash is 0', lambda: _eq(out(line(size='-') + line(size='7') + line(size='0'))['bytes'], 7))

group('malformed')
check('broken lines are counted and skipped', lambda: (lambda o: (_eq(o['requests'], 1), _eq(o['malformed'], 5)))(out(
    line() + '\n'
    + '10.0.0.1 - - [14/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 2000 100 "-" "a" 0.1\n'
    + '10.0.0.1 - - [14/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 100 "-" "a"\n'
    + '10.0.0.1 - - [32/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 100 "-" "a" 0.1\n'
    + '10.0.0.1 - - [14/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 abc "-" "a" 0.1\n')))
check('a file without valid lines', lambda: _eq(out('garbage\n\n'), {
    'requests': 0, 'malformed': 2, 'status': {'2xx': 0, '3xx': 0, '4xx': 0, '5xx': 0}, 'error_rate': 0, 'bytes': 0,
    'latency_ms': {'p50': None, 'p95': None, 'max': None}, 'top_paths': [], 'busiest_minute': None}))
check('an empty file', lambda: (lambda o: (_eq(o['requests'], 0), _eq(o['malformed'], 0)))(out('')))

group('latency')
check('nearest-rank percentiles over 20 values', lambda: _eq(
    out(''.join(line(rt=f'{v / 1000:.3f}') for v in [5, 1, 9, 13, 2, 7, 20, 3, 11, 4, 6, 8, 10, 12, 14, 15, 16, 17, 18, 19]))['latency_ms'],
    {'p50': 10, 'p95': 19, 'max': 20}))
check('one request', lambda: _eq(out(line(rt='0.250'))['latency_ms'], {'p50': 250, 'p95': 250, 'max': 250}))
check('milliseconds round half up', lambda: _eq(out(line(rt='0.0125') + line(rt='0.0005') + line(rt='3'))['latency_ms'], {'p50': 13, 'p95': 3000, 'max': 3000}))

group('paths')
check('query strings are dropped and ties sort alphabetically', lambda: _eq(out(
    line(req='GET /b?x=1 HTTP/1.1') + line(req='GET /b HTTP/1.1') + line(req='GET /a HTTP/1.1') + line(req='GET /c HTTP/1.1')
    + line(req='GET /a?q HTTP/1.1'))['top_paths'], [{'path': '/a', 'count': 2}, {'path': '/b', 'count': 2}, {'path': '/c', 'count': 1}]))
check('--top limits the list', lambda: _eq(len(out(''.join(line(req=f'GET /p{i} HTTP/1.1') for i in range(9)), '--top', '3')['top_paths']), 3))
check('default is 5', lambda: _eq(len(out(''.join(line(req=f'GET /p{i} HTTP/1.1') for i in range(9)))['top_paths']), 5))

group('time')
check('busiest minute in UTC across offsets', lambda: _eq(out(
    line(t='14/Dec/2026:23:30:10 -0130') + line(t='15/Dec/2026:01:00:50 +0000') + line(t='15/Dec/2026:01:00:00 +0000')
    + line(t='14/Dec/2026:10:00:00 +0000'))['busiest_minute'], '2026-12-15T01:00Z'))
check('a tie goes to the earliest minute', lambda: _eq(out(
    line(t='14/Dec/2026:10:05:00 +0000') + line(t='14/Dec/2026:10:05:30 +0000') + line(t='14/Dec/2026:12:03:00 +0200')
    + line(t='14/Dec/2026:12:03:59 +0200'))['busiest_minute'], '2026-12-14T10:03Z'))

group('cli')


def _missing():
    p = run('', path='/nonexistent/x.log')
    _eq(p.returncode, 1); _eq(p.stdout.strip(), ''); _eq('Traceback' in p.stderr, False); assert p.stderr.strip()


def _top(value):
    _eq(run(line(), '--top', '3').returncode, 0)  # a valid --top works, so exit 2 is the refusal
    p = run(line(), '--top', value)
    _eq(p.returncode, 2); _eq('Traceback' in p.stderr, False); assert p.stderr.strip()


check('missing file: exit 1, message, no output', _missing)
check('--top 0 is refused', lambda: _top('0'))
check('--top x is refused', lambda: _top('x'))
check('the example file works', lambda: _eq(json.loads(run('', path='/workspace/data/access.log').stdout)['requests'], 5))

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
