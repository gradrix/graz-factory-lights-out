"""Private, read-only projection of Lab cells, Studio revisions and Factory reports."""
import json
from functools import lru_cache
from pathlib import Path
from collections import Counter
if __package__:
    from . import evidence, revisions
else:
    import evidence, revisions


@lru_cache(maxsize=256)
def _assessment(serialized):
    # Cache only the presentation result. Return a fresh object to callers
    # because provisional rows override the finding.
    return json.dumps(evidence.assess(*json.loads(serialized)))


def assessment(rows, arm, k, expected=None):
    inputs = json.dumps([rows, arm, k, expected], sort_keys=True, separators=(',', ':'))
    if len(inputs) > 256000:
        return evidence.assess(rows, arm, k, expected)
    return json.loads(_assessment(inputs))


def comparison(base, candidate, meta, matched):
    groups = (base['rows'], candidate['rows'])
    k = candidate['k']
    if matched and base['done'] and candidate['done']:
        return assessment(groups[0]+groups[1], candidate['arm'], k, meta['names'])
    # Show historical or partial observations without allowing them to qualify for promotion.
    counts = [Counter(r['task'] for r in group) for group in groups]
    common = {task for task,n in counts[0].items() if n == k == counts[1][task]}
    result = assessment([r for group in groups for r in group if r['task'] in common], candidate['arm'], k)
    result['finding'] = 'Provisional' if matched else 'Unverified inputs'
    return result


def factory_runs(root, read):
    for path in sorted((root/'factory').glob('*/pair.json')):
        meta = read(path,{})
        if not meta.get('skill') or not meta.get('revision'):
            continue
        folder = path.parent
        report = read(folder/'factory-report.json',{})
        if not all(report.get(k)==v for k,v in meta.items()):
            report = dict(meta, finding='Awaiting report')
            report['completed'] = sum(1 for _ in folder.glob('*/measurement.json'))
        trials = []
        for path in sorted(folder.glob("pair-*/results.jsonl")):
            for index, line in enumerate(path.read_text().splitlines()):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                trials.append(dict(pair=path.parent.name, number=index+1, **{key:row.get(key) for key in
                    ("status", "attempts", "integrated", "steps", "calls", "minutes")}))
        if "completed" in report:
            report["completed"] += len(trials)
        yield dict(report, run=folder.name, trials=trials)


def snapshot(view):
    root = view.LAB
    cells = view.cells()
    for cell in cells:
        if cell['done']:
            revisions.attach_traces(root/'runs'/cell['cell'],cell['rows'])
    taxonomy = {t['dir']:t['archetype'] for t in evidence.lab.tasks_of(root/'suites'/'skill2env-lite-net')}
    studio = view.read_json(root/'studio/index.json', {})
    skills = {s['name']: s['versions'][0]['id'] for s in studio.get('skills', []) if s.get('versions')}
    catalog = set(view.read_json(Path(__file__).with_name('arms.json'), {})['arms']) | set(skills)
    factory = list(factory_runs(root,view.read_json))
    catalog.update(r['skill'] for r in factory)
    trials = []
    for c in cells:
        name, arm = c['cell'], c['arm']
        if not arm:
            continue
        catalog.add(arm)
        meta = view.read_json(root/'runs'/name/'inputs.json', {})
        row = {k:c[k] for k in ('cell','arm','done','tasks_done','tasks_total','model','code','health','started')}
        row.update(revision=meta.get('revision'), protocol=meta.get('protocol'), trials=len(c['rows']),
                   referenced=sum(bool(r.get('skill_opened')) for r in c['rows']))
        trials.append(row)
        if arm == 'none':
            continue
        base = next((b for b in cells if b['arm']=='none' and b['model']==c['model']
                     and b['tasks_file']==c['tasks_file'] and name.endswith('-'+arm.replace('+','-'))
                     and b['cell']==name[:-len(arm)]+'none'), None)
        if not base:
            continue
        bmeta = view.read_json(root/'runs'/base['cell']/'inputs.json', {})
        row['control'] = base['cell']
        row['matched'] = bool(meta.get('protocol') and meta['protocol']==bmeta.get('protocol'))
        row.update(comparison(base,c,meta,row['matched']))
        if row.get('score') and row['matched'] and base['done'] and c['done']:
            row.update(revisions.diagnostics((base,c),meta['names'],taxonomy))
            row['signals'] = revisions.signals(c['rows'])
        row['pairs'] = {}
        row['builds'] = {}
        for group in (base,c):
            for r in group['rows']:
                if str(r['task']).startswith('skilllab-build/') and r.get('trial'):
                    import play
                    if play.app_dir(root,group['cell'],r['trial']):
                        row['builds'][r['trial']] = view.PLAY_URL.rstrip('/')+'/'+group['cell']+'/'+r['trial']+'/'
                pair = row['pairs'].setdefault(r['task'], {'none':[], 'skill':[]})
                pair['none' if group is base else 'skill'].append([r.get('trial'),r.get('score')])
    queue, screens = [], []
    for path in sorted((root/'experiments').glob('*.json')):
        x = view.read_json(path,{})
        if x and x.get('kind') == 'explore':
            screens.append(ablations(x))
        if x and x.get('stage') != 'done':
            queue.append({k:x.get(k) for k in ('name','lane','stage','priority','paused')})
    releases = [{k:r[k] for k in ('skill','model','version')} for r in studio.get('releases',[])]
    return dict(ablations=screens, revisions=revisions.reports(view, cells, taxonomy), catalog=sorted(catalog-{'none'}), studio=skills, cells=sorted(trials,key=lambda c:c['started'] or '',reverse=True),
                workers=list(worker_runs(root,view.read_json)), factory=factory, lease=view.lease(), play=view.PLAY_URL, releases=releases, queue=queue)


def worker_runs(root, read):
    """Skill-free controls have their own denominator and no candidate revision."""
    for path in sorted((root/'factory').glob('*/factory-report.json')):
        report = read(path, {})
        if ('skill' in report and report['skill'] is None and report.get('protocol')
                and report.get('harness') in ('pi', 'scoped', 'gflo') and report.get('target')):
            yield {k:report.get(k) for k in ('protocol','harness','completed','target','accepted',
                                             'first_pass','tokens_per_success')}


def ablations(experiment):
    """Reuse skillexplore screens, whose removal_diff is variant minus full skill."""
    units = (experiment.get('results') or {}).get('units') or {}
    return dict(skill=experiment.get('skill'), name=experiment.get('name'),
                tasks=len(experiment.get('screen') or []), repeats=experiment.get('k'),
                units=[dict(unit=u, delta=r['removal_diff'], low=r.get('low90'), high=r.get('high90'),
                            input_share=(r.get('cost_share') or {}).get('tokens_in'))
                       for u,r in units.items() if r.get('removal_diff') is not None])
