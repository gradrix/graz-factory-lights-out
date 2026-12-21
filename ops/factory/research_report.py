"""Generate a private, portable review from pre-audited, redacted study exports."""
import json
from pathlib import Path
import re
import sys

from ops.skilllab.qualification import aa, compare


def report(studies):
    output = []
    for study in studies:
        arms, base, plan = (study[k] for k in ('arms', 'baseline', 'planned'))
        if len(arms) < 2 or base not in arms or len(set(arms)) != len(arms) or not plan:
            raise ValueError('invalid comparison')
        if not re.fullmatch('[a-f0-9]{64}', study['manifest']):
            raise ValueError('manifest digest required')
        rows = []
        for r in study['rows']:
            if r['arm'] not in arms or type(r['tokens']) is not int or r['tokens'] < 0:
                raise ValueError('invalid receipt')
            if r['read'] is not None and type(r['read']) is not bool:
                raise ValueError('invalid read')
            if r['status'] not in ('verified','failed','error','stopped','pass','miss','invalid'):
                raise ValueError('unexpected outcome')
            if r['valid'] and r['passed'] != (r['status'] in ('verified','pass')):
                raise ValueError('contradictory outcome')
            rows.append({k:r[k] for k in ('task','family','repeat','arm','passed','valid',
                                          'score','critical','seconds','tokens','read','status')})
            dims = r.get('dimensions', {})
            if any(not re.fullmatch('[a-z0-9_]{1,48}', k) or type(v) not in (int,float) or not 0 <= v <= 1 for k,v in dims.items()):
                raise ValueError('invalid dimensions')
            if dims and (abs(sum(dims.values())/len(dims)-r['score']) > .000051 or
                         all(v == 1 for v in dims.values()) != r['passed']):
                raise ValueError('inconsistent grade')
            rows[-1]['dimensions'] = dims
            if 'secondary' in r or 'fence' in r:
                outcomes = ('pass','wrong_output','worker_error','missing_output','timeout')
                if (r.get('reason') not in outcomes or r.get('secondary') not in outcomes or
                        type(r.get('fence')) is not bool or not r['valid'] or
                        r['passed'] != (r['reason'] == 'pass') or
                        (not r['fence'] and r['reason'] != r['secondary'])):
                    raise ValueError('inconsistent envelope replay')
                rows[-1].update({k:r[k] for k in ('reason','secondary','fence')})
        if any('secondary' in r for r in rows) and not all('secondary' in r for r in rows):
            raise ValueError('partial envelope replay')
        clock = study.get('clock', 'active')
        if clock not in ('active', 'request'):
            raise ValueError('unknown clock')
        captured = study.get('captured', 'unknown')
        if not re.fullmatch(r'unknown|[0-9-]{10} [0-9:]{5} UTC', captured):
            raise ValueError('invalid capture time')
        labels = [study['name'], *arms, *(x for t,f,_ in plan for x in (t,f))]
        if any(not re.fullmatch(r'[A-Za-z0-9 _./-]{1,80}', x) for x in labels):
            raise ValueError('use short public labels')
        method = aa if study.get('diagnostic') else compare
        contrasts = [method(rows, base, other, planned=plan) for other in arms if other != base]
        for result in contrasts:
            result['safety_assessed'] = False
        output.append(dict(clock=clock,captured=captured,name=study['name'], manifest=study['manifest'], rows=rows,
                           planned=plan, baseline=base, arms=arms, contrasts=contrasts))
    if not output or len({d['manifest'] for d in output}) != len(output):
        raise ValueError('expected unique studies')
    return output


def render(data):
    payload = json.dumps(report(data), allow_nan=False, sort_keys=True).replace('<',r'\u003c')
    template = Path(__file__).with_name('research.html').read_text()
    return template.replace('>[]</script>', '>'+payload+'</script>').replace(
        '<script src="/research.js">', '<script>'+Path(__file__).with_name('research.js').read_text())


if __name__ == '__main__':
    data = json.load(sys.stdin)
    if sys.argv[1:] == ["--json"]:
        print(json.dumps(report(data), allow_nan=False, sort_keys=True))
    else:
        print(render(data))
