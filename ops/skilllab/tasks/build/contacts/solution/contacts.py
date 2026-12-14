import csv, json, re, sys
from collections import Counter

HEADER = ['name', 'email', 'phone', 'company']


def clean_email(e):
    e = e.strip().lower()
    if not e:
        return '', True
    ok = e.count('@') == 1 and ' ' not in e and e.index('@') > 0 and '.' in e.split('@')[1]
    return e, ok


def clean_phone(p):
    d = re.sub(r'\D', '', p)
    if d.startswith('00'):
        d = d[2:]
    if not p.strip():
        return '', True
    return d, 7 <= len(d) <= 15


def main(argv):
    if len(argv) != 3:
        print('usage: contacts.py INPUT.csv OUTPUT.csv', file=sys.stderr)
        return 2
    src, dst = argv[1], argv[2]
    try:
        with open(src, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print(f'cannot read {src}: {e}', file=sys.stderr)
        return 1
    if not rows or [h.strip().lower() for h in rows[0]] != HEADER:
        print(f'{src}: expected header {",".join(HEADER)}', file=sys.stderr)
        return 1
    kept, skipped = [], []
    for line, row in enumerate(rows[1:], start=2):
        if len(row) != 4:
            skipped.append({'line': line, 'reason': f'expected 4 fields, found {len(row)}'})
            continue
        name, email, phone, company = row
        email, eok = clean_email(email)
        phone, pok = clean_phone(phone)
        if not eok:
            skipped.append({'line': line, 'reason': 'invalid email'})
        elif not pok:
            skipped.append({'line': line, 'reason': 'invalid phone'})
        elif not email and not phone:
            skipped.append({'line': line, 'reason': 'neither email nor phone'})
        else:
            kept.append({'name': name.strip(), 'email': email, 'phone': phone, 'company': company.strip()})
    parent = list(range(len(kept)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    first = {}
    for i, r in enumerate(kept):
        for key in (('e', r['email']), ('p', r['phone'])):
            if key[1]:
                if key in first:
                    a, b = find(i), find(first[key])
                    parent[max(a, b)] = min(a, b)
                else:
                    first[key] = i
    groups = {}
    for i in range(len(kept)):
        groups.setdefault(find(i), []).append(kept[i])
    people = []
    for g in groups.values():
        name = max(g, key=lambda r: len(r['name']))['name'] if g else ''
        for r in g:
            if len(r['name']) == len(name):
                name = r['name']
                break
        email = next((r['email'] for r in g if r['email']), '')
        phone = next(('+' + r['phone'] for r in g if r['phone']), '')
        counts = Counter(r['company'] for r in g if r['company'])
        best = max(counts.values(), default=0)
        company = next((r['company'] for r in g if r['company'] and counts[r['company']] == best), '')
        people.append({'name': name, 'email': email, 'phone': phone, 'company': company, 'n': len(g)})
    people.sort(key=lambda p: (p['name'].casefold(), p['email']))
    try:
        with open(dst, 'w', encoding='utf-8', newline='') as f:
            w = csv.writer(f)
            w.writerow(HEADER)
            for p in people:
                w.writerow([p[h] for h in HEADER])
    except OSError as e:
        print(f'cannot write {dst}: {e}', file=sys.stderr)
        return 1
    print(json.dumps({'rows': len(rows) - 1, 'people': len(people), 'merged': sum(p['n'] > 1 for p in people), 'skipped': skipped}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
