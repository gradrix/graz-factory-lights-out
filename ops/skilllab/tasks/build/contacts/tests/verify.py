"""Hidden checks of the contacts merge task: runs /workspace/contacts.py on prepared files."""
import csv, io, json, os, subprocess, tempfile

TOOL = '/workspace/contacts.py'
H = 'name,email,phone,company\n'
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


def run(text=None, raw=None, src=None):
    d = tempfile.mkdtemp()
    if src is None:
        src = os.path.join(d, 'in.csv')
        with open(src, 'wb') as f:
            f.write(raw if raw is not None else text.encode('utf-8'))
    dst = os.path.join(d, 'out.csv')
    p = subprocess.run(['python3', TOOL, src, dst], capture_output=True, text=True, timeout=60)
    rows = None
    if os.path.exists(dst):
        with open(dst, encoding='utf-8', newline='') as f:
            rows = list(csv.reader(f))
    return p, rows


def ok(text=None, raw=None):
    p, rows = run(text, raw)
    _eq(p.returncode, 0)
    _eq(rows[0], ['name', 'email', 'phone', 'company'])
    return json.loads(p.stdout), rows[1:]


group('cleaning')
check('emails lower-cased and trimmed, phones as + and digits', lambda: _eq(ok(H + 'Ana, ANA@Example.COM ,+370 (612) 345-67,Acme\n')[1],
                                                                          [['Ana', 'ana@example.com', '+37061234567', 'Acme']]))
check('a leading 00 is the same as +', lambda: _eq(ok(H + 'A,,0037061234567,\nB,,+370 612 34567,\n')[0]['people'], 1))
check('invalid rows are skipped with their line', lambda: (lambda r: (
    _eq([s['line'] for s in r['skipped']], [2, 3, 4, 5, 6]), _eq(r['people'], 1), _eq(r['rows'], 6)))(ok(
        H + 'a,not-an-email,,\nb,x@y,,\nc,,123,\nd,,,\ne,a b@c.d,,\nf,f@x.org,,\n')[0]))
check('rows with the wrong number of fields are skipped', lambda: _eq(ok(H + 'a,a@b.co\ng,g@x.org,,,extra\nh,h@x.org,,\n')[0]['skipped'], [
    {'line': 2, 'reason': ok(H + 'a,a@b.co\n')[0]['skipped'][0]['reason']},
    {'line': 3, 'reason': ok(H + 'g,g@x.org,,,extra\n')[0]['skipped'][0]['reason']}]))

group('merging')
check('same email merges', lambda: _eq(ok(H + 'A,a@x.org,,\nAnna,A@X.org,,\n')[0]['people'], 1))
check('same phone merges', lambda: _eq(ok(H + 'A,a@x.org,+370 600 00001,\nB,b@x.org,0037060000001,\n')[0]['merged'], 1))
check('chains merge: email then phone', lambda: (lambda r: (_eq(r[0]['people'], 2), _eq(r[0]['merged'], 1)))(ok(
    H + 'A,a@x.org,,\nB,a@x.org,+111 1111111,\nC,c@x.org,1111111111,\nD,d@x.org,,\n')))
check('a chain found late joins earlier groups', lambda: _eq(ok(
    H + 'A,a@x.org,,\nB,,+2222222,\nC,c@x.org,,\nD,a@x.org,2222222,\nE,c@x.org,2222222,\n')[0]['people'], 1))
check('different people stay apart', lambda: _eq(ok(H + 'A,a@x.org,1234567,\nB,b@x.org,7654321,\n')[0]['people'], 2))

group('fields')
check('longest name, earliest on a tie; first email and phone', lambda: _eq(ok(
    H + 'Jo,,+3333333,\nJo Smith,j@x.org,3333333,\nJo Smyth,J@X.ORG,+4444444,\n')[1], [['Jo Smith', 'j@x.org', '+3333333', '']]))
check('most frequent company, earliest on a tie', lambda: (
    _eq(ok(H + 'A,a@x.org,,Acme\nA,a@x.org,,Initech\nA,a@x.org,,Initech\n')[1][0][3], 'Initech'),
    _eq(ok(H + 'A,a@x.org,,Acme\nA,a@x.org,,Initech\nA,a@x.org,,\n')[1][0][3], 'Acme')))
check('a group without email keeps an empty email', lambda: _eq(ok(H + 'Z,,5555555,\n')[1], [['Z', '', '+5555555', '']]))

group('output')
check('sorted by name ignoring case, then email', lambda: _eq([r[:2] for r in ok(
    H + 'bob,b2@x.org,,\nAlice,a1@x.org,,\nBob,b1@x.org,,\nalice,a2@x.org,,\n')[1]], [
        ['Alice', 'a1@x.org'], ['alice', 'a2@x.org'], ['Bob', 'b1@x.org'], ['bob', 'b2@x.org']]))
check('quoted fields, commas, UTF-8 names and a byte order mark', lambda: _eq(ok(raw=('﻿' + H + '"Petraitė, Ana",ana@x.lt,,"Acme, UAB"\n').encode('utf-8'))[1], [
    ['Petraitė, Ana', 'ana@x.lt', '', 'Acme, UAB']]))
check('the example file', lambda: (lambda r: (_eq(r[0]['people'], 2), _eq(r[0]['merged'], 1), _eq(r[0]['rows'], 5)))(
    (lambda p: (json.loads(p[0].stdout), p[1]))(run(src='/workspace/data/contacts.csv'))))

group('errors')


def _bad(text=None, src=None, code=1):
    _eq(run(H + 'a,a@x.org,,\n')[0].returncode, 0)  # the tool works, so the codes below are its own
    p, rows = run(text, src=src) if src or text is not None else run('')
    _eq(p.returncode, code); _eq(rows, None); assert p.stderr.strip(); _eq('Traceback' in p.stderr, False)


check('missing input: exit 1, no output file', lambda: _bad(src='/nonexistent/in.csv'))
check('wrong header: exit 1, no output file', lambda: _bad('id,name\n1,2\n'))


def _usage():
    _eq(run(H + 'a,a@x.org,,\n')[0].returncode, 0)
    p = subprocess.run(['python3', TOOL, 'only-one'], capture_output=True, text=True, timeout=60)
    _eq(p.returncode, 2); _eq('Traceback' in p.stderr, False)


check('wrong arguments: exit 2', _usage)

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
