import csv, json, re, sys
from decimal import Decimal, ROUND_HALF_UP

HEADER = ['invoice_id', 'customer', 'item', 'quantity', 'unit_price', 'tax_rate']
CENT = Decimal('0.01')


def money(d):
    return str(d.quantize(CENT, ROUND_HALF_UP))


def main(path):
    try:
        with open(path, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print(f'cannot read {path}: {e}', file=sys.stderr)
        return 1
    if not rows or [h.strip() for h in rows[0]] != HEADER:
        print(f'{path}: expected header {",".join(HEADER)}', file=sys.stderr)
        return 1
    customers, names, invoices, errors = {}, {}, set(), []
    for line, row in enumerate(rows[1:], start=2):
        if not row or all(not c.strip() for c in row):
            continue
        if len(row) != 6:
            errors.append(dict(line=line, reason=f'expected 6 fields, found {len(row)}'))
            continue
        inv, cust, _, q, p, t = (c.strip() for c in row)
        reason = None
        if not cust:
            reason = 'customer is empty'
        elif not re.fullmatch(r'\d+', q) or int(q) <= 0:
            reason = 'quantity is not a positive whole number'
        elif not re.fullmatch(r'\d+(\.\d{1,4})?', p):
            reason = 'unit_price is not a number >= 0 with up to 4 decimals'
        elif not re.fullmatch(r'\d+(\.\d+)?', t) or Decimal(t) > 100:
            reason = 'tax_rate is not a number from 0 to 100'
        if reason:
            errors.append(dict(line=line, reason=reason))
            continue
        net = (int(q) * Decimal(p)).quantize(CENT, ROUND_HALF_UP)
        tax = (net * Decimal(t) / 100).quantize(CENT, ROUND_HALF_UP)
        key = cust.casefold()
        names.setdefault(key, cust)
        c = customers.setdefault(key, dict(net=Decimal(0), tax=Decimal(0), invoices=set()))
        c['net'] += net; c['tax'] += tax; c['invoices'].add(inv)
        invoices.add(inv)
    out = dict(customers={}, totals={}, invoices=len(invoices), errors=errors)
    for key in sorted(customers):
        c = customers[key]
        out['customers'][names[key]] = dict(net=money(c['net']), tax=money(c['tax']), gross=money(c['net'] + c['tax']), invoices=len(c['invoices']))
    net = sum((c['net'] for c in customers.values()), Decimal(0)); tax = sum((c['tax'] for c in customers.values()), Decimal(0))
    out['totals'] = dict(net=money(net), tax=money(tax), gross=money(net + tax))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 2 if errors else 0


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print('usage: invoice.py PATH', file=sys.stderr)
        sys.exit(1)
    sys.exit(main(sys.argv[1]))
