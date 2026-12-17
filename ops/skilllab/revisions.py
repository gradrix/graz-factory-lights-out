"""Direct revision comparisons. Never pool different protocols or select on partial results."""
import hashlib
import json
import tempfile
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
    return dict(signals=signals(rows), name=cell['arm'], cell=cell['cell'], revision=meta['revision'], passes=count,
                trials=len(rows), score=fmean(r['score'] for r in rows),
                seconds=fmean(r['agent_s'] for r in rows) if all(r.get('agent_s') is not None for r in rows) else None,
                tokens=sum(r['tokens_in']+r['tokens_out'] for r in rows)/count if count and costs else None,
                opened=sum(bool(r.get('skill_opened')) for r in rows))


def compare(event, cells, meta, taxonomy=None):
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
                   or meta[c['cell']].get('arm',c['arm']) != c['arm']
                   or any(not r.get('trial') or r.get('arm') != c['arm'] for r in c['rows'])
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
            report.update(finding=result['finding'], delta=result['score'], changes=result['score']['tasks_changed'],
                          versions=[summary(c,meta[c['cell']]) for c in group],
                          **diagnostics(group,tasks,taxonomy))
    return out or [dict(info, finding='Waiting for replay')]


def reports(view, cells, taxonomy=None):
    root = view.LAB
    state = view.read_json(root/'upstream/state.json', {})
    meta = {c['cell']:view.read_json(root/'runs'/c['cell']/'inputs.json', {}) for c in cells}
    arms = {c['arm'] for c in cells}
    output = []
    # A removal experiment is private metadata alongside a cell, never an upstream revision.
    for cell in cells:
        name = cell['cell']
        info = view.read_json(root/'runs'/name/'ablation.json',{})
        if not isinstance(info,dict) or not all(isinstance(info.get(k),str) and info[k].strip()
                                                for k in ('unit','previous','revision')):
            continue
        parents = [c for c in cells if c['arm']==info.get('previous')
                   and meta[c['cell']].get('revision')==info['revision']
                   and meta[c['cell']].get('protocol')==meta[name].get('protocol')]
        if len(parents)!=1 or cell['arm'].endswith('+forced')!=parents[0]['arm'].endswith('+forced'):
            continue
        event = dict(arm='Removal experiment · '+info['unit'],previous=info['previous'],variant=cell['arm'])
        output.extend(r for r in compare(event,cells,meta,taxonomy) if r.get('cell')==name)
    for event in reversed(state.get('events', [])):
        output.extend(compare(event,cells,meta,taxonomy))
        forced = event['variant'] + '+forced'
        if forced in arms and event.get('previous'):
            output.extend(compare(dict(event,variant=forced,previous=event['previous']+'+forced'),cells,meta,taxonomy))
    return output


def signals(rows):
    traces = [r['trace'] for r in rows if r.get('trace')]
    return dict(observed=len(traces), selected=sum(bool(t['selected']) for t in traces),
                names=Counter(name for t in traces for name in t['selected']),
                tested=sum(t['test_after_read'] for t in traces))


def diagnostics(group, tasks, taxonomy=None):
    """Task means with equal repeat counts. Only complete verifier dimensions enter category means."""
    details, categories, kinds = [], {}, {}
    for task in tasks:
        runs = [[r for r in c['rows'] if r['task'].split('/')[-1] == task] for c in group]
        scores = [fmean(r['score'] for r in rows) for rows in runs]
        previous, current = runs[-2:]
        if taxonomy and taxonomy.get(task) and all(r['task'].startswith('skill2env/') for r in previous + current):
            kinds.setdefault(taxonomy[task], []).append(scores[-1]-scores[-2])
        def change(key):
            if all(r.get(key) is not None for r in previous + current):
                return fmean(r[key] for r in current) - fmean(r[key] for r in previous)
        details.append(dict(task=task, scores=scores, delta=scores[-1]-scores[-2],
                            trials=[[r.get('trial') for r in rows] for rows in runs],
                            **{'delta_'+key:change(key) for key in ('tokens_in','tokens_out','turns','tool_calls','agent_s')}))
        for dim in set.intersection(*(set(r.get('dims') or {}) for r in previous + current)):
            categories.setdefault(dim, []).append(fmean(r['dims'][dim] for r in current)
                                                   - fmean(r['dims'][dim] for r in previous))
    def aggregate(groups):
        return [dict(category=k,tasks=len(v),delta=fmean(v)) for k,v in sorted(groups.items())]
    return dict(details=sorted(details,key=lambda d:d['delta']),
                categories=aggregate(categories), archetypes=aggregate(kinds))

def index_traces(cell):
    """Offline backfill of request signals. Never rewrite historical measurements."""
    source = (cell/'rows.jsonl').read_bytes()
    wanted = {json.loads(line)['trial'] for line in source.splitlines() if line.strip()}
    signals = {}
    seen = set()
    for path in (cell/'jobs').glob('**/agent/trajectory.json'):
        trial = path.parent.parent.name
        if trial not in wanted or path.resolve()!=path.absolute() or not path.is_file():
            continue
        if trial in seen:
            signals.pop(trial,None)
            continue
        seen.add(trial)
        try:
            steps = json.loads(path.read_text()).get('steps')
            if steps:
                signals[trial] = evidence.lab.trace_signals(steps)
        except (ValueError,TypeError,AttributeError,OSError):
            continue
    with tempfile.NamedTemporaryFile(mode='w',dir=cell,delete=False) as f:
        json.dump(dict(sha256=hashlib.sha256(source).hexdigest(),signals=signals),f)
    from pathlib import Path
    Path(f.name).replace(cell/'trace-index.json')
    return len(signals)


def attach_traces(cell, rows):
    index = cell/'trace-index.json'
    if not index.is_file() or index.is_symlink():
        return
    try:
        data = json.loads(index.read_text())
        if data['sha256'] == hashlib.sha256((cell/'rows.jsonl').read_bytes()).hexdigest():
            for row in rows:
                if not row.get('trace') and row.get('trial') in data['signals']:
                    row['trace'] = data['signals'][row['trial']]
    except (KeyError,ValueError,TypeError,OSError):
        return
