"""Hidden checks of the invoice task: runs /workspace/invoice.py on prepared files."""
import json, os, subprocess, tempfile

TOOL = '/workspace/invoice.py'
HEAD = 'invoice_id,customer,item,quantity,unit_price,tax_rate\n'
results = {}
current = None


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


def run(text, raw=None):
    with tempfile.NamedTemporaryFile('wb', suffix='.csv', delete=False) as f:
        f.write(raw if raw is not None else text.encode())
    p = subprocess.run(['python3', TOOL, f.name], capture_output=True, text=True, timeout=60)
    os.unlink(f.name)
    return p


def _eq(a, b):
    assert a == b, f"{a!r} != {b!r}"


def _gross():
    from decimal import Decimal, ROUND_HALF_UP
    q = Decimal("0.01")
    net = (Decimal(999999) * Decimal("12345.6789")).quantize(q, ROUND_HALF_UP)
    return str(net + (net * Decimal(21) / 100).quantize(q, ROUND_HALF_UP))


def out(text, raw=None, status=None):
    p = run(text, raw)
    if status is not None:
        assert p.returncode == status, f'exit {p.returncode}, stderr {p.stderr[-300:]}'
    return json.loads(p.stdout)


group('basics')
check('sample-like file sums by customer', lambda: (lambda o: (
    _eq(o['customers']['Northwind'], {'net': '74.87', 'tax': '15.72', 'gross': '90.59', 'invoices': 1}),
    _eq(o['customers']['Contoso, Ltd'], {'net': '760.00', 'tax': '0.00', 'gross': '760.00', 'invoices': 1}),
    _eq(o['totals'], {'net': '834.87', 'tax': '15.72', 'gross': '850.59'}), _eq(o['invoices'], 2)))(
    out(HEAD + 'A-100,Northwind,Paper,3,4.99,21\nA-100,Northwind,Toner,1,59.90,21\nA-101,"Contoso, Ltd",Consulting,8,95,0\n', status=0)))


check('invoices count distinct ids per customer', lambda: (lambda o: (_eq(o['customers']['Acme']['invoices'], 2), _eq(o['invoices'], 3)))(
    out(HEAD + 'X1,Acme,a,1,1,0\nX1,Acme,b,1,1,0\nX2,Acme,c,1,1,0\nX3,Beta,d,1,1,0\n', status=0)))
check('money is printed as strings with two decimals', lambda: (lambda o: _eq(o['customers']['Acme'], {'net': '5.00', 'tax': '0.50', 'gross': '5.50', 'invoices': 1}))(
    out(HEAD + 'X1,Acme,a,5,1,10\n', status=0)))
check('empty error list on a clean file', lambda: _eq(out(HEAD + 'X1,Acme,a,1,1,0\n', status=0)['errors'], []))

group('rounding')
check('half up on tax (2.675 -> 2.68)', lambda: _eq(out(HEAD + 'R1,Acme,a,1,26.75,10\n')['customers']['Acme']['tax'], '2.68'))
check('half up on net with 4-decimal prices', lambda: _eq(out(HEAD + 'R1,Acme,a,3,0.0050,0\n')['customers']['Acme']['net'], '0.02'))
check('sums of rounded lines, not rounded sums', lambda: (lambda c: (_eq(c['net'], '0.03'), _eq(c['tax'], '0.03')))(
    out(HEAD + 'R1,Acme,a,1,0.01,50\nR1,Acme,b,1,0.01,50\nR1,Acme,c,1,0.01,50\n')['customers']['Acme']))
check('no binary float drift (0.1 + 0.2)', lambda: _eq(out(HEAD + 'R1,Acme,a,1,0.10,0\nR1,Acme,b,1,0.20,0\n')['totals']['net'], '0.30'))
check('large amounts stay exact', lambda: _eq(out(HEAD + 'R1,Acme,a,999999,12345.6789,21\n')['totals']['gross'], _gross()))


group('errors')
BAD = [('x', '1', '21', 'quantity'), ('0', '1', '21', 'quantity'), ('1.5', '1', '21', 'quantity'), ('-2', '1', '21', 'quantity'),
       ('1', 'abc', '21', 'unit_price'), ('1', '-1', '21', 'unit_price'), ('1', '1.23456', '21', 'unit_price'),
       ('1', '1', '101', 'tax_rate'), ('1', '1', 'abc', 'tax_rate')]
for q, p, t, field in BAD:
    check(f'{field} {q}/{p}/{t} is reported on its line', lambda q=q, p=p, t=t: (lambda o: (
        _eq([e['line'] for e in o['errors']], [3]), _eq(o['totals']['net'], '1.00'), _eq(o['invoices'], 1), _eq(bool(o['errors'][0]['reason'].strip()), True)))(
        out(HEAD + f'E1,Acme,ok,1,1,0\nE2,Acme,bad,{q},{p},{t}\n', status=2)))
check('empty customer is an error', lambda: _eq([e['line'] for e in out(HEAD + 'E1, ,a,1,1,0\nE2,Acme,b,1,1,0\n', status=2)['errors']], [2]))
check('wrong number of fields is an error', lambda: _eq([e['line'] for e in out(HEAD + 'E1,Acme,a,1,1\nE2,Acme,b,1,1,0\n', status=2)['errors']], [2]))
check('the reason names the field', lambda: (lambda r: _eq('quantity' in r.lower() or 'qty' in r.lower(), True))(
    out(HEAD + 'E1,Acme,a,two,1,0\n', status=2)['errors'][0]['reason']))

group('names')
check('names are trimmed and case-insensitive, first spelling kept', lambda: (lambda o: (
    _eq(list(o['customers']), ['Acme Corp']), _eq(o['customers']['Acme Corp']['net'], '3.00')))(
    out(HEAD + 'N1,  Acme Corp ,a,1,1,0\nN2,ACME CORP,b,1,1,0\nN3,acme corp,c,1,1,0\n', status=0)))
check('keys sorted ignoring case', lambda: _eq(list(out(HEAD + 'S1,beta,a,1,1,0\nS2,Alpha,a,1,1,0\nS3,gamma,a,1,1,0\n')['customers']), ['Alpha', 'beta', 'gamma']))
check('first spelling comes from the first valid row', lambda: _eq(list(out(HEAD + 'N1,ACME,a,x,1,0\nN2,Acme,b,1,1,0\n')['customers']), ['Acme']))

group('csv')
check('quoted fields with commas and quotes', lambda: _eq(list(out(HEAD + 'Q1,"Smith, ""Jr"" & Co",a,1,1,0\n', status=0)['customers']), ['Smith, "Jr" & Co']))
check('UTF-8 byte order mark is ignored', lambda: _eq(out('', raw=b'\xef\xbb\xbf' + (HEAD + 'B1,Acme,a,1,1,0\n').encode(), status=0)['invoices'], 1))
check('blank lines are skipped without errors, line numbers still count them', lambda: (lambda o: (
    _eq([e['line'] for e in o['errors']], [5]), _eq(o['invoices'], 2)))(out(HEAD + 'B1,Acme,a,1,1,0\n\nB2,Acme,b,1,1,0\nB3,Acme,c,zz,1,0\n', status=2)))
check('non-ASCII names survive', lambda: _eq(list(out(HEAD + 'U1,Café Zoë,a,1,1,0\n', status=0)['customers']), ['Café Zoë']))

group('failures')


def _missing():
    p = subprocess.run(['python3', TOOL, '/nonexistent/file.csv'], capture_output=True, text=True, timeout=60)
    _eq(p.returncode, 1); _eq(p.stdout.strip(), ''); _eq('Traceback' in p.stderr, False); _eq(bool(p.stderr.strip()), True)


def _header():
    p = run('id,name\n1,2\n')
    _eq(p.returncode, 1); _eq(p.stdout.strip(), ''); _eq('Traceback' in p.stderr, False)


check('missing file: exit 1, message, no traceback', _missing)
check('wrong header: exit 1, no output', _header)
check('header only: empty summary, exit 0', lambda: (lambda o: (_eq(o['customers'], {}), _eq(o['invoices'], 0), _eq(o['totals']['net'], '0.00')))(out(HEAD, status=0)))

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
