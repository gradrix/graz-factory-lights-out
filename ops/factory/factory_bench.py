"""Paired, local-only Factory builds. Run from a frozen checkout under a Factory lease."""
import argparse
import hashlib
import http.client
import json
from pathlib import Path
import re
import subprocess
import time

import loop
import engine
import team
from gflo import gpu_turn
from gflo.hosted import client_for


def require_local_service():
    """Probe the same fixed loopback service as local_config, without redirects or credentials."""
    conn = http.client.HTTPConnection('127.0.0.1',18000,timeout=5)
    try:
        conn.request('GET','/health')
        if conn.getresponse().status != 200:
            raise RuntimeError('Local inference unavailable. Benchmark paused before next attempt.')
    finally:
        conn.close()


def schedule(cases, repeats, challenger='specialists'):
    if challenger not in ('specialists', 'progressive'):
        raise ValueError('unknown challenger')
    if not isinstance(cases, list) or not cases or repeats < 1:
        raise ValueError('need cases and positive repeats')
    ids = set()
    for case in cases:
        key = case['id']
        if (not re.fullmatch('[a-z][a-z0-9_-]{0,48}', key) or key in ids or
                not case['request'].strip() or not case['oracle'].strip() or
                team.check_probe(dict(probe=case['oracle']))):
            raise ValueError('invalid case or duplicate ID')
        ids.add(key)
    rows = []
    for repeat in range(repeats):
        for i, case in enumerate(cases):
            arms = ('basic', challenger)
            for arm in (arms[::-1] if (i+repeat)%2 else arms):
                rows.append(dict(case=case['id'], repeat=repeat, arm=arm))
    return rows


def local_config(base):
    if base['endpoint'] != 'http://127.0.0.1:18000':
        raise ValueError('local rig only')
    config = {k:base[k] for k in ('image','endpoint','api_key_file','sampling') if k in base}
    return dict(config, model='qwen4-35b',mode='local',loop='atoms',worker='pi',use_server_context=True,
                role_reasoning={'coder':'xhigh'},thinking_budget=None, public_docs=False,
                atom_context=True,scratch_python=True,structured_plan=True,request_budget=dict(seconds=5400,max_calls=100))


def seed(repo):
    (repo/'tests').mkdir(parents=True)
    (repo/'app.py').write_text('def version():\n    return "1"\n')
    (repo/'tests/test_version.py').write_text('import app\n\ndef test_version():\n    assert app.version()=="1"\n')
    (repo/'pyproject.toml').write_text('[project]\nname="sample"\nversion="1.0"\nrequires-python=">=3.11"\ndependencies=[]\n')
    for args in (['init','-q'], ['add','.'], ['-c','user.name=trial','-c','user.email=test@example.invalid','commit','-qm','seed']):
        subprocess.run(['git',*args],cwd=repo,check=True)


def evaluate(out, case, config):
    repo = out/'repo'
    seed(repo)
    image = config['image']
    before = team.verify(repo, case['oracle'], image)
    if before['passed'] or before['timed_out']:
        raise ValueError('independent check must fail on seed without timeout')
    envs = Path.home()/'gflo-bench/envs'
    result = loop.run(case['request'],repo,out/'engine',config=config,progressive=config.get('progressive',False),
                      registry=json.loads(engine.REGISTRY.read_text()),client_for=client_for,
                      run_steps=engine.queue_runner(out/'state',envs),environment_store=envs)
    if result['status'] != 'delivered':
        return dict(status=result['status'], stage=result.get('outcome',{}).get('stopped_at'))
    work = result['integration']
    gate = team.release_check(result,loop.git(work,'rev-parse','HEAD')) if config['specialists'] else 'basic'
    report = team.verify(work, case['oracle'], image)
    (out/'independent.json').write_text(json.dumps(report))
    return dict(status='verified' if report['passed'] else 'failed_holdout',gate=gate)


def measure(out, case, config):
    start = time.time()
    try:
        row = evaluate(out,case,config)
    except Exception as exc:
        row = dict(status='error',error=type(exc).__name__)
        (out/'error.txt').write_text(str(exc))
    end = time.time()
    budget = out/'engine/request-budget.json'
    calls = json.loads(budget.read_text())['calls'] if budget.exists() else []
    tokens = sum((c.get('usage') or {}).get('total_tokens',0) for c in calls)
    if any(c['model'] != config['model'] for c in calls):
        raise RuntimeError('unexpected model')
    return dict(row, calls=len(calls), tokens=tokens, unmetered=sum(not c.get('usage') for c in calls),
                active_seconds=round(end-start-gpu_turn.paused_between(start,end),2))


def summary(rows, challenger='specialists'):
    report = {}
    for arm in ('basic',challenger):
        subset = [r for r in rows if r['arm']==arm]
        n = sum(r['status']=='verified' for r in subset)
        seconds = sum(r['active_seconds'] for r in subset)
        unmetered = sum(r['unmetered'] for r in subset)
        report[arm] = dict(attempted=len(subset),verified=n,active_seconds=round(seconds,2),
                           unmetered=unmetered, tokens_per_success=round(sum(r['tokens'] for r in subset)/n)
                           if n and not unmetered else None,
                           verified_per_active_hour=round(3600*n/seconds,3) if seconds else None)
    pairs = {}
    for row in rows:
        key = (row.get('case'), row.get('repeat'))
        pairs.setdefault(key,{})[row['arm']] = row['status']=='verified'
    outcomes = dict(both=0, basic_only=0, neither=0, incomplete=0)
    outcomes[challenger+'_only'] = 0
    for pair in pairs.values():
        if len(pair) < 2:
            outcomes['incomplete'] += 1
        elif pair['basic'] and pair[challenger]:
            outcomes['both'] += 1
        elif pair['basic']:
            outcomes['basic_only'] += 1
        elif pair[challenger]:
            outcomes[challenger+'_only'] += 1
        else:
            outcomes['neither'] += 1
    report['pairs'] = outcomes
    return report


def source_digest():
    root = Path(__file__).resolve().parents[2]
    h = hashlib.sha256()
    for folder in ('gflo','ops/factory'):
        for path in sorted((root/folder).rglob('*')):
            if path.suffix in ('.py','.mjs') and path.is_file():
                h.update(json.dumps([str(path.relative_to(root)),hashlib.sha256(path.read_bytes()).hexdigest()]).encode())
    h.update(engine.REGISTRY.read_bytes())
    return h.hexdigest()


def run(out, cases, base, repeats, challenger='specialists', *, check=None):
    plan = schedule(cases,repeats,challenger)
    config = local_config(base)
    out.mkdir(parents=True,exist_ok=False)
    frozen = json.dumps(cases,sort_keys=True)
    (out/'cases.json').write_text(frozen)
    manifest = dict(source=source_digest(),suite=hashlib.sha256(frozen.encode()).hexdigest(),plan=plan,
                    config={k:v for k,v in config.items() if k!='api_key_file'})
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2))
    results = []
    for i, item in enumerate(plan):
        if (out/'STOP').exists():
            break
        if check:
            check()
        if source_digest() != manifest['source']:
            raise RuntimeError('source changed during run')
        case = next(c for c in cases if c['id']==item['case'])
        folder = out/str(i)
        folder.mkdir()
        result = measure(folder,case,dict(config,specialists=item['arm']=='specialists',
                                         progressive=item['arm']=='progressive'))
        row = dict(item,**result)
        record = folder/'engine/record.json'
        if item['arm']=='progressive' and record.exists():
            row['route'] = json.loads(record.read_text()).get('progressive',{}).get('status')
        with (out/'results.jsonl').open('a') as f:
            f.write(json.dumps(row)+'\n')
        results.append(row)
        print(json.dumps(row),flush=True)
        (out/'summary.json').write_text(json.dumps(summary(results,challenger),indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('out','cases','config'):
        parser.add_argument(key,type=Path)
    parser.add_argument('--repeats',type=int,default=2)
    parser.add_argument('--challenger',choices=['specialists','progressive'],default='specialists')
    args = parser.parse_args()
    run(args.out.resolve(),json.loads(args.cases.read_text()),json.loads(args.config.read_text()),args.repeats,args.challenger,check=require_local_service)
