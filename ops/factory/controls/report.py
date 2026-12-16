"""Summarize every scheduled arm, including non-deliveries. Does not read prompts."""
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def measure(folder, factory):
    report = read(folder/('record.json' if factory else 'result.json'))
    calls = read(folder/('request-budget.json' if factory else 'budget.json')).get('calls', [])
    seconds = report.get('seconds')
    if factory and report.get('finished'):
        seconds = report['finished'] - report['started']
    status = report.get('status', 'incomplete')
    missing = sum((call.get('usage') or {}).get('total_tokens') is None for call in calls)
    if report.get('independent') and report.get('regression'):
        ok = all(report[test].get('passed') is True for test in ('independent','regression'))
        status = 'verified' if ok else 'failed'
    return dict(base=report.get('base'),status=status, seconds=round(seconds,2) if seconds is not None else None,
                calls=len(calls), missing=missing,
                tokens=sum((c.get('usage') or {}).get('total_tokens') or 0 for c in calls),
                models=sorted({str(c.get('model')) for c in calls}))


def comparison(root):
    for case in ('bulk_close','literal_search'):
        rows = {arm:measure(root/f'{case}-{arm}',arm=='factory') for arm in ('solo','skill','factory')}
        bases = {r['base'] for r in rows.values()}
        yield dict(case=case,arms=rows,matched_base=len(bases)==1 and None not in bases)


if __name__ == '__main__':
    print(json.dumps(list(comparison(Path(sys.argv[1]))),indent=2))
