import argparse, json, math, re, sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

LINE = re.compile(r'^(\S+) (\S+) (\S+) \[(\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4})\] '
                  r'"(\S+) (\S+) (\S+)" (\d{3}) (\d+|-) "([^"]*)" "([^"]*)" (\d+(?:\.\d+)?)$')


def positive(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a whole number of at least 1')
    if n < 1:
        raise argparse.ArgumentTypeError('must be a whole number of at least 1')
    return n


def nearest(values, p):
    return values[max(1, math.ceil(p / 100 * len(values))) - 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('path')
    ap.add_argument('--top', type=positive, default=5)
    a = ap.parse_args()
    try:
        with open(a.path, encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
    except OSError as e:
        print(f'cannot read {a.path}: {e.strerror}', file=sys.stderr)
        return 1
    status, paths, minutes, ms = Counter(), Counter(), Counter(), []
    requests = malformed = size = errors = 0
    for line in lines:
        m = LINE.match(line)
        when = None
        if m:
            try:
                when = datetime.strptime(m.group(4), '%d/%b/%Y:%H:%M:%S %z')
            except ValueError:
                m = None
        if not m:
            malformed += 1
            continue
        requests += 1
        code = int(m.group(8))
        if 200 <= code <= 599:
            status[f'{code // 100}xx'] += 1
        errors += 500 <= code <= 599
        size += 0 if m.group(9) == '-' else int(m.group(9))
        ms.append(int((Decimal(m.group(12)) * 1000).quantize(Decimal(1), ROUND_HALF_UP)))
        paths[m.group(6).split('?', 1)[0]] += 1
        minutes[when.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')] += 1
    ms.sort()
    out = {
        'requests': requests, 'malformed': malformed,
        'status': {k: status[k] for k in ('2xx', '3xx', '4xx', '5xx')},
        'error_rate': round(errors / requests, 4) if requests else 0,
        'bytes': size,
        'latency_ms': {'p50': nearest(ms, 50), 'p95': nearest(ms, 95), 'max': ms[-1]} if ms else {'p50': None, 'p95': None, 'max': None},
        'top_paths': [{'path': p, 'count': c} for p, c in sorted(paths.items(), key=lambda kv: (-kv[1], kv[0]))[:a.top]],
        'busiest_minute': min(minutes, key=lambda k: (-minutes[k], k)) if minutes else None,
    }
    print(json.dumps(out, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
