"""Hidden checks of the inventory task: runs /workspace/inventory.mjs against temporary files."""
import json, os, subprocess, tempfile

TOOL = '/workspace/inventory.mjs'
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


def db():
    return os.path.join(tempfile.mkdtemp(), 'stock.json')


def inv(path, *args):
    return subprocess.run(['node', TOOL, '--db', path, *args], capture_output=True, text=True, timeout=60)


def ok(path, *args):
    p = inv(path, *args)
    _eq(p.returncode, 0)
    return p.stdout


def report(path, *args):
    return json.loads(ok(path, 'report', *args))


def fails(path, code, *args):
    assert ok(db(), 'add', 'ABC', '1', '--name', 'x') == '', 'the tool must work'
    before = open(path).read() if os.path.exists(path) else None
    p = inv(path, *args)
    _eq(p.returncode, code)
    assert p.stderr.strip(), 'no message'
    _eq('    at ' in p.stderr, False)
    _eq(open(path).read() if os.path.exists(path) else None, before)


group('stock')


def _add_remove():
    d = db()
    _eq(ok(d, 'add', 'ab-1', '5', '--name', 'Bolt', '--price', '0.10'), '')
    ok(d, 'add', 'AB-1', '3'); ok(d, 'remove', 'ab-1', '2')
    _eq(report(d)['items'], [{'sku': 'AB-1', 'name': 'Bolt', 'qty': 6, 'price': '0.10', 'value': '0.60'}])


def _sorted():
    d = db()
    for s in ['ZED', 'ALPHA', 'M-9']:
        ok(d, 'add', s, '1', '--name', s.lower())
    _eq([i['sku'] for i in report(d)['items']], ['ALPHA', 'M-9', 'ZED'])
    _eq(report(d)['items'][0]['price'], '0.00')


def _update():
    d = db()
    ok(d, 'add', 'NUT', '1', '--name', 'Nut', '--price', '2')
    ok(d, 'add', 'NUT', '1', '--name', 'Hex nut', '--price', '2.5')
    ok(d, 'price', 'nut', '3.05')
    _eq(report(d)['items'][0], {'sku': 'NUT', 'name': 'Hex nut', 'qty': 2, 'price': '3.05', 'value': '6.10'})


def _empty():
    _eq(report(db()), {'items': [], 'total_value': '0.00'})


check('add, add again, remove; SKU upper-cased', _add_remove)
check('report sorted by SKU; default price 0.00', _sorted)
check('add and price change name and price', _update)
check('report of a new file', _empty)

group('money')


def _cents():
    d = db()
    ok(d, 'add', 'A01', '3', '--name', 'a', '--price', '0.10')
    ok(d, 'add', 'B01', '1', '--name', 'b', '--price', '0.20')
    _eq(report(d)['total_value'], '0.50')
    ok(d, 'add', 'C01', '7', '--name', 'c', '--price', '19.99')
    _eq(report(d)['total_value'], '140.43')
    ok(d, 'add', 'D01', '1000000', '--name', 'd', '--price', '123456.78')
    _eq(report(d)['items'][3]['value'], '123456780000.00')


def _low():
    d = db()
    ok(d, 'add', 'A01', '2', '--name', 'a', '--price', '1.5')
    ok(d, 'add', 'B01', '10', '--name', 'b', '--price', '1')
    ok(d, 'add', 'C01', '4', '--name', 'c', '--price', '0.25')
    r = report(d, '--low', '5')
    _eq([i['sku'] for i in r['items']], ['A01', 'C01']); _eq(r['total_value'], '4.00')


check('exact to the cent, large values too', _cents)
check('--low lists and totals only items below N', _low)

group('history')


def _history():
    d = db()
    ok(d, 'add', 'A01', '5', '--name', 'a'); ok(d, 'add', 'B01', '1', '--name', 'b')
    ok(d, 'remove', 'A01', '2'); ok(d, 'price', 'A01', '1'); ok(d, 'add', 'a01', '4')
    _eq(json.loads(ok(d, 'history', 'a01')), [{'op': 'add', 'qty': 5, 'seq': 1}, {'op': 'remove', 'qty': 2, 'seq': 3}, {'op': 'add', 'qty': 4, 'seq': 4}])
    _eq(json.loads(ok(d, 'history', 'B01')), [{'op': 'add', 'qty': 1, 'seq': 2}])


def _refused_no_seq():
    d = db()
    ok(d, 'add', 'A01', '1', '--name', 'a')
    inv(d, 'remove', 'A01', '5')
    ok(d, 'add', 'A01', '1')
    _eq([h['seq'] for h in json.loads(ok(d, 'history', 'A01'))], [1, 2])


check('history per SKU with file-wide sequence numbers', _history)
check('refused requests do not use a sequence number', _refused_no_seq)

group('refused')


def _setup():
    d = db()
    ok(d, 'add', 'A01', '2', '--name', 'a', '--price', '1')
    return d


check('removing more than the stock: exit 1, nothing changes', lambda: fails(_setup(), 1, 'remove', 'A01', '3'))
check('unknown SKU: exit 1', lambda: (fails(_setup(), 1, 'remove', 'NOPE', '1'), fails(_setup(), 1, 'price', 'NOPE', '1'), fails(_setup(), 1, 'history', 'NOPE')))
check('a new SKU without a name: exit 1', lambda: fails(_setup(), 1, 'add', 'B01', '1'))


def _broken_file():
    d = db()
    with open(d, 'w') as f:
        f.write('{not json')
    fails(d, 1, 'add', 'A01', '1', '--name', 'a')


check('a file that is not JSON: exit 1, file untouched', _broken_file)

group('usage')
for label, args in [('unknown command', ['sell', 'A01', '1']), ('unknown option', ['add', 'A01', '1', '--name', 'a', '--colour', 'red']),
                    ('quantity 0', ['add', 'A01', '0', '--name', 'a']), ('quantity 1.5', ['remove', 'A01', '1.5']),
                    ('short SKU', ['add', 'AB', '1', '--name', 'a']), ('SKU with a space', ['add', 'A 01', '1', '--name', 'a']),
                    ('price with 3 decimals', ['price', 'A01', '1.005']), ('negative price', ['price', 'A01', '-1']),
                    ('missing quantity', ['remove', 'A01']), ('--low 0', ['report', '--low', '0'])]:
    check(f'{label}: exit 2, nothing changes', lambda a=args: fails(_setup(), 2, *a))

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
