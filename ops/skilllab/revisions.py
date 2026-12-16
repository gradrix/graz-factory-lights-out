"""Direct revision comparisons. Never pool different protocols or select on partial results."""
from collections import Counter
from statistics import fmean

if __package__:
    from . import evidence
else:
    import evidence


def summary(cell, meta):
    rows = cell['rows']
    count = sum(bool(r.get('passed')) for r in rows)
    costs = all(r.get('tokens_in') and r.get('tokens_out') for r in rows)
    return dict(name=cell['arm'], cell=cell['cell'], revision=meta['revision'], passes=count,
                trials=len(rows), score=fmean(r['score'] for r in rows),
                seconds=fmean(r['agent_s'] for r in rows) if all(r.get('agent_s') is not None for r in rows) else None,
                tokens=sum(r['tokens_in']+r['tokens_out'] for r in rows)/count if count and costs else None,
                opened=sum(bool(r.get('skill_opened')) for r in rows))


def compare(event, cells, meta):
    names = ['none',event.get('previous'),event['variant']]
    info = {k:event.get(k) for k in ('arm','commit','variant','previous','experiment','at')}
    out = []
    for new in cells:
        if new['arm'] != names[-1]:
            continue
        data = meta[new['cell']]
        protocol, tasks = data.get('protocol'), data.get('names', [])
        k = new['k']
        report = dict(info, model=new['model'], cell=new['cell'], tasks=len(tasks), repeats=k,
                      finding='Awaiting matched trials', completed=len(new['rows']))
        out.append(report)
        if not protocol or not tasks or len(set(tasks)) != len(tasks) or not names[1]:
            continue
        group = []
        for name in names[:2]:
            matches = [c for c in cells if c['arm']==name and c['model']==new['model']
                       and meta[c['cell']].get('protocol')==protocol]
            # Multiple possible controls require an explicit choice, never cherry-pick by score.
            if len(matches) != 1:
                break
            group.append(matches[0])
        else:
            group.append(new)
            if any(not c['done'] or c['k']!=k or not meta[c['cell']].get('revision')
                   or meta[c['cell']].get('names')!=tasks
                   or Counter(r['task'].split('/')[-1] for r in c['rows']) != {t:k for t in tasks}
                   or any(r.get('score') is None or r.get('passed') is None or r.get('reward_valid') is False for r in c['rows'])
                   or len({r.get('trial') for r in c['rows']}) != len(c['rows']) for c in group):
                continue
            if meta[new['cell']]['revision'] == meta[group[1]['cell']]['revision']:
                report['finding'] = 'Identical revisions'
                continue
            rows = [dict(r, arm=label) for c,label in zip(group[1:],('none','new')) for r in c['rows']]
            result = evidence.assess(rows,'new',k,tasks)
            if not result.get('score'):
                continue
            details = []
            for t in tasks:
                scores = [fmean(r['score'] for r in c['rows'] if r['task'].split('/')[-1]==t) for c in group]
                details.append(dict(task=t, scores=scores, delta=scores[2]-scores[1]))
            report.update(finding=result['finding'], delta=result['score'], changes=result['score']['tasks_changed'],
                          versions=[summary(c,meta[c['cell']]) for c in group],
                          details=sorted(details,key=lambda d:d['delta']))
    return out or [dict(info, finding='Waiting for replay')]


def reports(view, cells):
    root = view.LAB
    state = view.read_json(root/'upstream/state.json', {})
    meta = {c['cell']:view.read_json(root/'runs'/c['cell']/'inputs.json', {}) for c in cells}
    return [result for event in reversed(state.get('events', [])) for result in compare(event,cells,meta)]
