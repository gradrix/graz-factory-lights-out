"""Hidden checks of the todo API task: starts /workspace/server.py and calls it over HTTP."""
import json, os, socket, subprocess, tempfile, threading, time
import urllib.error, urllib.request

TOOL = '/workspace/server.py'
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


class Server:
    def __init__(self, db=None):
        self.db = db or os.path.join(tempfile.mkdtemp(), 'todos.json')
        s = socket.socket(); s.bind(('127.0.0.1', 0)); self.port = s.getsockname()[1]; s.close()
        self.p = subprocess.Popen(['python3', TOOL, '--port', str(self.port), '--db', self.db],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if self.call('GET', '/health')[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=data, method=method,
                                     headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                text = r.read()
                return r.status, (json.loads(text) if text else None), r.headers.get('Content-Type', '')
        except urllib.error.HTTPError as e:
            text = e.read()
            try:
                return e.code, json.loads(text) if text else None, e.headers.get('Content-Type', '')
            except ValueError:
                return e.code, text, e.headers.get('Content-Type', '')

    def stop(self):
        self.p.terminate()
        self.p.wait(timeout=10)


def err(s, method, path, status, body=None, raw=None):
    code, out, kind = s.call(method, path, body, raw)
    _eq(code, status)
    assert isinstance(out, dict) and isinstance(out.get('error'), str) and out['error'], out
    assert 'json' in kind, kind


S = Server()
group('crud')
check('health', lambda: _eq(S.call('GET', '/health')[:2], (200, {'ok': True})))
check('create two, ids from 1, title trimmed', lambda: (
    _eq(S.call('POST', '/todos', {'title': '  Buy milk '})[:2], (201, {'id': 1, 'title': 'Buy milk', 'done': False, 'due': None})),
    _eq(S.call('POST', '/todos', {'title': 'Pay rent', 'due': '2026-12-31'})[:2], (201, {'id': 2, 'title': 'Pay rent', 'done': False, 'due': '2026-12-31'}))))
check('read one and the list', lambda: (
    _eq(S.call('GET', '/todos/2')[:2], (200, {'id': 2, 'title': 'Pay rent', 'done': False, 'due': '2026-12-31'})),
    _eq([t['id'] for t in S.call('GET', '/todos')[1]], [1, 2])))
check('patch changes only the given fields', lambda: (
    _eq(S.call('PATCH', '/todos/1', {'done': True, 'due': '2027-01-02'})[:2], (200, {'id': 1, 'title': 'Buy milk', 'done': True, 'due': '2027-01-02'})),
    _eq(S.call('PATCH', '/todos/1', {'due': None})[1]['due'], None)))
check('delete gives 204 and the todo is gone', lambda: (
    _eq(S.call('DELETE', '/todos/2')[:2], (204, None)), _eq(S.call('GET', '/todos/2')[0], 404)))
check('ids continue after a delete', lambda: _eq(S.call('POST', '/todos', {'title': 'Third'})[1]['id'], 3))

group('filters')
check('done filter', lambda: (
    _eq([t['id'] for t in S.call('GET', '/todos?done=true')[1]], [1]),
    _eq([t['id'] for t in S.call('GET', '/todos?done=false')[1]], [3])))
check('text search ignores case, combines with done', lambda: (
    S.call('POST', '/todos', {'title': 'buy BREAD'}),
    _eq([t['id'] for t in S.call('GET', '/todos?q=BUY')[1]], [1, 4]),
    _eq([t['id'] for t in S.call('GET', '/todos?q=buy&done=false')[1]], [4])))

group('validation')
for label, method, path, body in [
        ('empty title', 'POST', '/todos', {'title': '   '}), ('title too long', 'POST', '/todos', {'title': 'x' * 101}),
        ('title not text', 'POST', '/todos', {'title': 5}), ('missing title', 'POST', '/todos', {}),
        ('not a calendar date', 'POST', '/todos', {'title': 'a', 'due': '2026-02-30'}),
        ('bad date format', 'POST', '/todos', {'title': 'a', 'due': '24.12.2026'}),
        ('unknown field', 'POST', '/todos', {'title': 'a', 'priority': 1}),
        ('done not boolean', 'PATCH', '/todos/1', {'done': 'yes'}),
        ('body not an object', 'POST', '/todos', ['title'])]:
    check(label + ': 400 with an error', lambda m=method, p=path, b=body: err(S, m, p, 400, b))
check('broken JSON: 400', lambda: err(S, 'POST', '/todos', 400, raw=b'{"title": '))
check('a refused request changes nothing', lambda: (
    _eq(len(S.call('GET', '/todos')[1]), 3), _eq(S.call('GET', '/todos/1')[1]['done'], True),
    _eq(S.call('POST', '/todos', {'title': 'Fifth'})[1]['id'], 5)))
check('100 characters is allowed', lambda: _eq(S.call('POST', '/todos', {'title': 'y' * 100})[0], 201))

group('errors')
check('unknown id: 404 on get, patch, delete', lambda: (
    err(S, 'GET', '/todos/99', 404), err(S, 'PATCH', '/todos/99', 404, {'done': True}), err(S, 'DELETE', '/todos/99', 404)))
check('unknown path: 404', lambda: err(S, 'GET', '/nothing', 404))
check('unsupported method: 405', lambda: (err(S, 'DELETE', '/todos', 405), err(S, 'POST', '/todos/1', 405, {'title': 'x'})))

group('durability')


def _restart():
    S.stop()
    T = Server(S.db)
    try:
        items = T.call('GET', '/todos')[1]
        _eq([t['id'] for t in items], [1, 3, 4, 5, 6])
        _eq(T.call('DELETE', '/todos/6')[0], 204)
        T.stop()
        U = Server(S.db)
        try:
            _eq(U.call('POST', '/todos', {'title': 'after restarts'})[1]['id'], 7)
        finally:
            U.stop()
    finally:
        if T.p.poll() is None:
            T.stop()


def _parallel():
    V = Server()
    try:
        ids, errors = [], []

        def make(i):
            try:
                ids.append(V.call('POST', '/todos', {'title': f'task {i}'})[1]['id'])
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        threads = [threading.Thread(target=make, args=(i,)) for i in range(20)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        _eq(errors, [])
        _eq(sorted(ids), list(range(1, 21)))
        _eq(len(V.call('GET', '/todos')[1]), 20)
        V.stop()
        W = Server(V.db)
        try:
            _eq(len(W.call('GET', '/todos')[1]), 20)
        finally:
            W.stop()
    finally:
        if V.p.poll() is None:
            V.stop()


check('restarts keep the todos and never reuse an id', _restart)
check('twenty creates at once: twenty ids, all kept and saved', _parallel)

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
