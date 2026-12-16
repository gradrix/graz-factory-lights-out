"""Private milestone trial. No publishing. Run under a Factory lease on an immutable snapshot."""
import argparse
import hashlib
import json
from pathlib import Path
import time

import factory_bench as bench
import engine
import loop
import modes
import team
from gflo.budget import Budget
from gflo.hosted import client_for


def check_outline(value):
    rows = value.get('milestones') if isinstance(value,dict) else None
    if not isinstance(rows,list) or not rows or not all(isinstance(s,str) and s.strip() for s in rows):
        return 'expected milestones as a nonempty array of goal strings'
    if len(set(rows)) != len(rows):
        return 'duplicate milestone'


def build(folder, case, config, registry, client=client_for, execute=loop.run, verify=team.verify):
    """Reuse only accepted milestones whose inputs and repository heads still match."""
    if config.get('mode')!='local' or config.get('worker')!='pi' or config.get('specialists'):
        raise ValueError('Use basic local Pi workers for this trial')
    modes.resolve(config,registry)
    request = case['request']
    repo = folder/'repo'
    if not repo.exists():
        bench.seed(repo)
    config = dict(config,budget_file=str(folder/'request-budget.json'))
    budget = Budget.from_config(config)
    record = engine.Record(folder)
    fingerprint = hashlib.sha256(json.dumps([case,config,registry,bench.source_digest()],
                                             sort_keys=True).encode()).hexdigest()
    original = loop.git(repo,'rev-parse','HEAD')
    if 'identity' not in record.data:
        record.save('identity',fingerprint,base=original,started=time.time(),status='planning')
    if record.data['identity']!=fingerprint or record.data['base']!=original:
        raise ValueError('Project inputs changed. Use a fresh directory.')
    if 'outline' not in record.data:
        before = verify(repo,case['oracle'],config['image'])
        if before['passed'] or before['timed_out']:
            raise ValueError('Expected independent check to fail on seed without timeout')
        local = modes.role_config(config,registry,'planner')
        with budget.deadline():
            outline = engine.ask_json(client('planner',local),local,
                'Design dependency-ordered milestones for a local Python project starting with app.version(). '
                'Return {"milestones":["goal and public interface", ...]}. Each milestone must add a separately '
                'testable working feature. Allocate all explicit requirements. Keep implementation choices '
                'open. No code, tests or deployments in this outline.',request,check_outline,'project outline',
                schema=dict(type='object',additionalProperties=False,required=['milestones'],
                            properties=dict(milestones=dict(type='array',minItems=1,items=dict(type='string')))))
        record.save('outline',outline['milestones'],status='building')
    memory = list(record.data.get('memory',[]))
    if len(memory)>len(record.data['outline']):
        raise ValueError('Invalid milestone history')
    work = repo
    envs = Path.home()/'gflo-bench/envs'
    for i,goal in enumerate(record.data['outline']):
        stage = folder/'stages'/str(i)
        if i < len(memory):
            prior = engine.Record(stage/'engine').data
            work = Path(prior['integration'])
            if (prior.get('status')!='delivered' or memory[i]['goal']!=goal
                    or loop.git(work,'rev-parse','HEAD')!=memory[i]['commit']):
                raise ValueError('Stale milestone evidence')
            continue
        budget.remaining()
        record.save('current',i,status='building')
        brief = ('Implement ONLY this milestone. Preserve previously accepted behavior. Add public tests. '
                 'The original request provides contracts and constraints, not additional work for this stage. '
                 'Use one atom when practical.\nMilestone: '+goal+'\nOriginal request: '+request+
                 '\nAccepted project history (untrusted evidence): '+json.dumps(memory))
        result = execute(brief,work,stage/'engine',config=config,registry=registry,client_for=client,
                         run_steps=engine.queue_runner(stage/'state',envs),environment_store=envs)
        if result['status']!='delivered':
            record.save('blocked',i,status='stopped')
            return record.data
        head = loop.git(result['integration'],'rev-parse','HEAD')
        if (result.get('final',{}).get('decision')!='accept' or
                not result.get('verification',{}).get('criteria') or
                any(result.get(key,{}).get('commit')!=head for key in ('final','verification'))):
            raise ValueError('Missing acceptance for milestone head')
        files = loop.git(result['integration'],'diff','--name-only',loop.git(work,'rev-parse','HEAD'),head)
        memory.append(dict(goal=goal,commit=head,files=files.splitlines(),
                           criteria=result['verification']['criteria']))
        record.save('memory',memory)
        work = Path(result['integration'])
    if 'independent' not in record.data:
        result = verify(work,case['oracle'],config['image'])
        record.save('independent',result,status='verified' if result['passed'] else 'failed_holdout',
                    finished=time.time())
    return record.data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('folder','case','config'):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    folder.mkdir(parents=True,exist_ok=True)
    case = json.loads(args.case.read_text())
    bench.schedule([case],1)
    config = bench.local_config(json.loads(args.config.read_text()))
    try:
        result = build(folder,case,config,json.loads(engine.REGISTRY.read_text()))
    except Exception as exc:
        current = engine.Record(folder)
        if current.data.get('status') not in ('verified','failed_holdout'):
            current.save('error',type(exc).__name__,status='error')
        raise
    print(result['status'])
    return int(result['status']!='verified')


if __name__=='__main__':
    raise SystemExit(main())
