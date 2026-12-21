"""Run frozen local role comparisons or complete isolated Factory requests under a GPU lease."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from ops.skilllab import evidence, qualification

ROOT = Path(__file__).resolve().parents[2]


def score(role, row):
    if role == 'qa':
        return int(row['decision'] == {'correct':'pass', 'defective':'repair'}[row['label']])
    if role == 'researcher':
        return int(row['correct'])
    if role == 'planner':
        p, r = row['file_precision'], row['file_recall']
        return 2*p*r/(p+r) if p+r else 0
    if role == 'delivery':
        return int(row['status'] == 'delivered' and bool((row.get('verification') or {}).get('commit')))
    raise ValueError(role)


def pairs(out, role, config, skill, repeats, items, run, snapshots=None):
    evidence.local_only(config)
    if not items or repeats < 2 or not (skill/'SKILL.md').is_file():
        raise ValueError('Need a skill, items and at least two repeats')
    out.mkdir(parents=True, exist_ok=True)
    revision = evidence.digest([evidence.tree(skill)])
    def fingerprint():
        return evidence.digest([role, config, repeats, items, {n:evidence.tree(p) for n,p in (snapshots or {}).items()},
                                {d:evidence.tree(ROOT/d) for d in ('gflo','ops/skilllab','ops/factory','ops/benchmark','ops/models')}])
    identity = dict(model=config.get('roles',{}).get('coder',config['model']) if role=='delivery' else config['model'], role=role, tasks=len(items), repeats=repeats,
                    skill=skill.name, revision=revision, protocol=fingerprint())
    evidence.freeze(out/'pair.json', identity)
    rows = []
    for seed in range(repeats):
        for i, key in enumerate(sorted(items)):
            for arm in (('none','skill') if (seed+i)%2 == 0 else ('skill','none')):
                folder = out/f'{seed}-{i}-{arm}'
                folder.mkdir(exist_ok=True)
                result = folder/'measurement.json'
                if not result.exists():
                    local = dict(config, sampling=dict(config.get('sampling') or {}, seed=seed))
                    local.pop('skill_file', None)
                    local.pop('role_skills', None)
                    local.pop('skill_evidence', None)
                    if arm == 'skill':
                        local['skill_file'] = str(skill.resolve())
                    start = time.monotonic()
                    row = run(items[key], local, folder)
                    if not row.get('scored', True):
                        raise RuntimeError('Unscored trial. Resolve the service error and resume this run.')
                    value = score(role, row)
                    evidence.freeze(result, dict(arm=arm, task=key, repeat=seed, score=value, passed=value==1,
                                                 skill_opened=False, agent_s=time.monotonic()-start,
                                                 label=row.get('label'), status=row.get('status'),
                                                 repairs=len(row.get('repairs', []))))
                receipt = json.loads(result.read_text())
                if (receipt["arm"], receipt["task"], receipt["repeat"]) != (arm, key, seed):
                    raise ValueError("Mismatched paired receipt")
                rows.append(receipt)
    if fingerprint() != identity['protocol'] or evidence.digest([evidence.tree(skill)]) != revision:
        raise ValueError('Inputs changed during evaluation. Discard this run.')
    report = dict(identity, **evidence.assess(rows, 'skill', repeats))
    # Unknown relationships are one conservative cluster. Only declared families
    # permit estimating across-family uncertainty.
    families = {k: (v.get('family') if isinstance(v, dict) else None) or 'unclassified'
                for k, v in items.items()}
    plan = [(task, family, i) for task, family in families.items() for i in range(repeats)]
    screen = [dict(r, family=families[r['task']], valid=True, critical=False, seconds=r['agent_s'])
              for r in rows]
    report['comparison'] = qualification.compare(screen, 'none', 'skill', planned=plan)
    report['comparison']['safety_assessed'] = False
    if role == 'qa':
        report['review_errors'] = {}
        for arm in ('none', 'skill'):
            subset = [r for r in rows if r['arm'] == arm]
            report['review_errors'][arm] = {
                name: dict(errors=sum(not r['passed'] for r in subset if r['label'] == label),
                           total=sum(r['label'] == label for r in subset))
                for name, label in [('defects_not_caught','defective'), ('valid_not_accepted','correct')]}
        report['by_label'] = {label:evidence.lab.paired([r for r in rows if r['label']==label], 'skill','none','score')
                              for label in ('correct','defective')}
        if not all(report['by_label'].values()):
            report['finding'] = 'Incomplete'
    if role == 'delivery':
        report['delivery'] = {a:dict(repairs=sum(r['repairs'] for r in rows if r['arm']==a),
                                    interventions=sum(r['status']=='needs owner' for r in rows if r['arm']==a))
                              for a in ('none','skill')}
    evidence.publish(out, report)
    return report


def deliver(item, config, folder):
    repo = folder/'repo'
    if not repo.exists():
        subprocess.run(['git','clone','--no-local','--no-checkout','--',item['repo'],str(repo)], check=True)
        subprocess.run(['git','-C',str(repo),'checkout','-B','evaluation',item['commit']],check=True)
        subprocess.run(['git','-C',str(repo),'remote','remove','origin'],check=True)
    head = subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
    if head != item['commit']:
        raise ValueError('Expected a pinned repository commit')
    evidence.freeze(folder/'config.json',config)
    (folder/'request.txt').write_text(item['request'])
    with (folder/'run.log').open('a') as log:
        proc = subprocess.run([sys.executable, str(ROOT/'ops/factory/engine.py'), 'run', folder/'request.txt',
                               '--repo',repo,'--out',folder/'engine','--config',folder/'config.json',
                               '--state',folder/'state','--environment-store',Path.home()/'gflo-bench/envs'],
                              cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
    if proc.returncode not in (0,2):
        raise RuntimeError('Factory execution failed. Inspect the private run.log.')
    return json.loads((folder/'engine/record.json').read_text())


def configuration(role, base, registry):
    from ops.factory.modes import role_config
    evidence.local_only(base)
    if role != 'delivery':
        local = role_config(base, registry, role)
        if role == 'qa':
            local['review_reasoning'] = local['reasoning']
        return local
    coder = role_config(base, registry, 'coder')
    return dict(base, model=base.get('model') or coder['model'], sampling=coder.get('sampling', {}))


def main():
    from ops.benchmark import rolebench as bench
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role',choices=['qa','researcher','planner','delivery'])
    for name in ('items','config','skill','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--repeats',type=int,default=3)
    a = parser.parse_args()
    base = json.loads(a.config.read_text())
    evidence.local_only(base)
    registry = json.loads(bench.REGISTRY.read_text())
    config = configuration(a.role, base, registry)
    snapshots = {}
    if a.role == 'delivery':
        items = json.loads(a.items.read_text())
        for item in items.values():
            if not Path(item['repo']).is_absolute():
                raise ValueError('Use absolute local repository paths')
        run = deliver
    else:
        if a.role == 'qa':
            entries = bench.qa_items.load(a.items)
        else:
            snapshots, tasks = (bench.plan if a.role=='planner' else bench.research).load(a.items)
            if a.role == 'researcher':
                tasks = [t for t in tasks if t.get('snapshot') in snapshots and 'answer' in t]
            entries = [(t['id'],t) for t in tasks]
        items = dict(entries)
        if len(items) != len(entries):
            raise ValueError('Duplicate task IDs')
        def run(item, local, folder):
            client = bench.ModelWorker(local,None)
            if a.role == 'qa':
                return bench.qa_row(client,local,folder.name,item)
            text = bench.skill_prompt(local)
            if a.role == 'planner':
                return bench.plan.plan_row(client,local,item,snapshots[item['id']],text)
            return bench.research.research_row(client,local,item,bench.research.Tools(snapshots),text)
    report = pairs(a.out.resolve(),a.role,config,a.skill.resolve(),a.repeats,items,run,snapshots)
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
