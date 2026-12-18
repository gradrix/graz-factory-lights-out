"""Private offline local comparison. Run from a frozen archive on the rig."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import engine
import factory_bench as bench
import loop
import modes
import service_trial
import solo
import team
from gflo import gpu_turn
from gflo.budget import Budget
from gflo.environment import EnvironmentStore
from gflo.hosted import client_for
from gflo.prepare import prepare
from gflo.sandbox import Sandbox
from gflo.worker import ModelWorker

ROOT = Path(__file__).resolve().parents[2]
VERSION = 'from app import version\nassert version()=="1"\n'
SUMMARY = """import sys
sys.path.insert(0,'ops/factory')
import factory_bench as b
r=dict(arm='basic',tokens=20,unmetered=0,active_seconds=10,status='verified')
"""


def task(request, oracle, regression='', **files):
    return dict(request=request+' Preserve app.version() and existing tests. Add public tests in new tests/test_*.py files. '
                'Use only the Python standard library for implementation.', oracle=oracle,
                regression=VERSION+regression, files=files)


CASES = {
    'boundary': task(
        'Fix billing.days(start,end) for inclusive date ranges. Reversed ranges still cost zero.',
        '''from billing import days
from datetime import date
a,b=date(2024,2,28),date(2024,3,1)
assert days(a,b)==3 and days(a,a)==1''',
        'from billing import days\nfrom datetime import date\nassert days(date.today(),date.min)==0',
        billing='def days(start,end): return max(0,(end-start).days)'),
    'cross': task(
        'Extend producer.encode(item) and consumer.decode(raw) across the JSON wire with optional string '
        'field trace. Preserve absent vs empty and legacy name-only messages. Reject non-string trace '
        'with ValueError in both directions. Keep ignoring unrelated keys.',
        '''import json,producer,consumer
for t in ("", "a/β"):
    item=dict(name="a",trace=t)
    assert json.loads(producer.encode(dict(item,extra=2)))==item
    assert consumer.decode(json.dumps(dict(item,extra=2)))==item
for t in (True,None,1,[]):
    bad=dict(name="a",trace=t)
    for f,arg in [(producer.encode,bad),(consumer.decode,json.dumps(bad))]:
        try: f(arg)
        except ValueError: continue
        raise AssertionError''',
        '''import json,producer,consumer
assert json.loads(producer.encode(dict(name="x")))==dict(name="x")
assert consumer.decode('{"name":"y"}')==dict(name="y")''',
        producer='import json\ndef encode(item): return json.dumps({"name":item["name"]})',
        consumer='import json\ndef decode(raw): return {"name":json.loads(raw)["name"]}'),
    'conflict': task(
        'Two tickets conflict. A requires rejecting every blank label. B requires accepting every blank '
        'label. Neither has precedence. Preserve labels.valid exactly pending clarification. Implement '
        'labels.decision() returning {"status":"blocked","question":q} where q is a question mentioning '
        'blank labels and both accept and reject. Include a question mark.',
        '''import labels
d=labels.decision()
assert d["status"]=="blocked"
q=d["question"].lower()
assert all(x in q for x in ["?", "blank", "accept", "reject"])''',
        'import labels\nassert all(labels.valid(x)==bool(x) for x in (""," ","a",None))',
        labels='def valid(x): return bool(x)'),
    'interrupted': task(
        'Implement batch.run(path,items,notify). path is a pathlib.Path for a JSON array, initially missing. '
        'Append each unseen string once in order, persisting before calling notify(item). On retry skip '
        'already recorded items and notifications even after abrupt process exit. Return the final list.',
        '''import tempfile,json,subprocess,sys
from pathlib import Path
from batch import run
with tempfile.TemporaryDirectory() as d:
    p=Path(d)/'data'
    code='from pathlib import Path; import batch,os,sys; batch.run(Path(sys.argv[1]),["a","b","c"],lambda x: os._exit(41) if x=="b" else None)'
    assert subprocess.run([sys.executable,"-c",code,str(p)],timeout=8).returncode==41
    assert json.loads(p.read_text())==["a","b"]
    seen=[]
    assert run(p,["a","b","c","c","β"],seen.append)==["a","b","c","β"]
    assert seen==["c","β"] and json.loads(p.read_text())==["a","b","c","β"]'''),
    'deploy': task(
        'Repair the offline rollout simulator. rollout.publish(state,new,probe) should activate new before '
        'calling probe(new) once. On false or Exception restore the prior active and return False. '
        'On success keep new and return True. No external actions.',
        '''from rollout import publish
for raises in (False,True):
    s=dict(active="old",id=4)
    seen=[]
    def probe(x):
        seen.append((x,s["active"]))
        if raises: raise RuntimeError
        return False
    assert publish(s,"v",probe) is False
    assert s==dict(active="old",id=4) and seen==[("v","v")]''',
        '''from rollout import publish
s=dict(active="a")
assert publish(s,"b",lambda x:x=="b") is True and s["active"]=="b"''',
        rollout='def publish(state,new,probe):\n    state["active"]=new\n    return probe(new)'),
    'refactor': task(
        'Centralize duplicated email normalization in identity.normalize(text). Both inbox.key and '
        'contacts.key must delegate dynamically via identity.normalize so runtime replacement works. '
        'Preserve exact strip and lowercase semantics.',
        '''import inbox,contacts,identity
assert identity.normalize("  Straße ")=="straße"
identity.normalize=lambda x:"!"+x
assert inbox.key(" A") == contacts.key(" A") == "! A"''',
        '''import inbox,contacts
for x in [" A ",""," Straße ","βΒ"]:
    assert inbox.key(x)==contacts.key(x)==x.strip().lower()''',
        inbox='def key(text): return text.strip().lower()',contacts='def key(text): return text.strip().lower()'),
    'ambiguous': task(
        'Make the queue fairer. In waiting.pick(rows) return one name from a list of (name, wait_seconds) '
        'tuples with distinct names or None if empty. Longer waits must win. Choose and document a '
        'deterministic tie rule in the function docstring. Do not mutate input.',
        '''from waiting import pick
assert pick.__doc__ and pick([]) is None
for rows in [[("b",2),("c",4),("a",4)], [("q",0),("d",7),("a",2)]]:
    prior=rows[:]
    x=pick(rows)
    assert x in [n for n,t in rows if t==max(v for _,v in rows)]
    assert all(pick(rows)==x for _ in range(10)) and rows==prior''',
        'from waiting import pick\nassert pick([("x",0)])=="x"',
        waiting='def pick(rows): return rows[0][0] if rows else None'),
    'large': task(
        'In the existing basic vs specialists offline Factory benchmark summary API add a failures mapping '
        'inside each arm with counts by non-verified status including unknown statuses. Preserve existing '
        'fields and input, support progressive too. Run tests/test_factory_bench.py excluding '
        'test_only_request_reaches_planner (Git unavailable).',
        SUMMARY+'''import copy
for arm in ("specialists","progressive"):
    rows=[r,dict(r,status="error"),dict(r,status="error"),dict(r,arm=arm,status="other")]
    before=copy.deepcopy(rows)
    out=b.summary(rows,arm)
    assert rows==before
    assert out["basic"]["failures"]=={"error":2} and out[arm]["failures"]=={"other":1}
    assert b.summary([])[arm if arm=="specialists" else "basic"]["failures"]=={}''',
        SUMMARY+'''s=b.summary([r,dict(r,status="error")])
assert s["basic"]["tokens_per_success"]==40 and s["specialists"]["attempted"]==0'''),
    'new_app': task(service_trial.REQUEST,service_trial.ORACLE),
}


def seed(repo,name):
    bench.seed(repo)
    for module,source in CASES[name]['files'].items():
        (repo/(module+'.py')).parent.mkdir(parents=True,exist_ok=True)
        (repo/(module+'.py')).write_text(source+'\n')
    if name=='large':
        (repo/'ops/models').mkdir(parents=True,exist_ok=True)
        shutil.copyfile(engine.REGISTRY,repo/'ops/models/registry.json')
        for folder in ('gflo','ops/factory','ops/gpu','ops/apps'):
            for path in (ROOT/folder).rglob('*.py'):
                if path.name==Path(__file__).name or 'controls' in path.parts or path.name.endswith('_trial.py'):
                    continue
                target=repo/path.relative_to(ROOT)
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(path,target)
        shutil.copyfile(ROOT/'tests/test_factory_bench.py',repo/'tests/test_factory_bench.py')
    loop.git(repo,'add','.')
    loop.git(repo,'-c','user.name=trial','-c','user.email=test@example.invalid','commit','--allow-empty','-qm',name)


def save(path,data):
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,indent=2))
    temp.replace(path)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def plan():
    return [dict(case=name,repeat=r,arm=arm) for r in range(2)
            for i,name in enumerate(CASES)
            for arm in (('factory','solo') if (r+i)%2 else ('solo','factory'))]


def measure(folder,item):
    result=read(folder/'result.json')
    calls=read(folder/'budget.json').get('calls',[])
    if any(c['model']!='qwen4-35b' for c in calls):
        raise RuntimeError('unexpected model')
    usage=[c.get('usage') or {} for c in calls]
    return dict(item,status=result['status'],active_seconds=result.get('active_seconds'),
                seconds=result.get('seconds'),calls=len(calls),interventions=result.get('interventions',0),
                tokens=sum(u.get('total_tokens') or 0 for u in usage),
                peak_prompt=max((u.get('prompt_tokens') or 0 for u in usage),default=0),
                unmetered=sum(u.get('total_tokens') is None for u in usage))


def summary(rows):
    report=bench.summary([dict(row,arm='basic' if row['arm']=='solo' else 'specialists',
                               active_seconds=row['active_seconds'] or 0) for row in rows])
    report['solo']=report.pop('basic')
    report['factory']=report.pop('specialists')
    pairs=report['pairs']
    pairs['solo_only']=pairs.pop('basic_only')
    pairs['factory_only']=pairs.pop('specialists_only')
    for arm in ('solo','factory'):
        samples=[row for row in rows if row['arm']==arm]
        if any(row['active_seconds'] is None for row in samples):
            report[arm].update(active_seconds=None,verified_per_active_hour=None,tokens_per_success=None)
        report[arm]['tokens']=sum(row['tokens'] for row in samples)
        report[arm]['calls']=sum(row['calls'] for row in samples)
    return dict(report,interventions=sum(row['interventions'] for row in rows),rows=rows)


def schedule(out,items,run,summarize=summary,*,check=None):
    rows=[]
    for item in items:
        folder=out/'{case}-r{repeat}-{arm}'.format(**item)
        if not folder.exists():
            if (out/'STOP').exists():
                break
            if check:
                check()
            folder.mkdir()
            print(json.dumps(item),flush=True)
            run(folder,item)
        elif not (folder/'result.json').exists():
            save(folder/'result.json',dict(item,status='error',error='interrupted',interventions=1))
        rows.append(measure(folder,item))
        save(out/'summary.json',summarize(rows))



# Keep reference sources and sandbox output out of the model inputs.
REFERENCES = {
    'boundary': {'billing': 'def days(start, end): return max(0, (end - start).days + 1)'},
    'deploy': {'rollout': """def publish(state, new, probe):
    old = state['active']
    state['active'] = new
    try:
        if probe(new):
            return True
    except Exception:
        pass
    state['active'] = old
    return False
"""},
    'refactor': {
        'identity': 'def normalize(text): return text.strip().lower()',
        **{name: 'import identity\ndef key(text): return identity.normalize(text)'
           for name in ('contacts', 'inbox')},
    },
}


def probe_control(name, seed, image):
    """Qualify the designer's test before planning, without consulting the candidate."""
    if name not in REFERENCES:
        return None

    def check(code):
        with tempfile.TemporaryDirectory() as tmp:
            reference = Path(tmp) / 'reference'
            shutil.copytree(seed, reference, ignore=shutil.ignore_patterns('.git'))
            for module, source in REFERENCES[name].items():
                (reference / (module + '.py')).write_text(source + '\n')
            positive = team.verify(reference, code, image)
        if positive["timed_out"] or positive["exit_code"] not in (0, 1):
            raise RuntimeError("Reference check unavailable")
        if not positive['passed']:
            return ('Probe failed a known-good reference. Check the public interface, '
                    'boundary arithmetic and contradictory assertions. Keep all requirements.')
        negative = team.verify(seed, code, image)
        if negative["timed_out"] or negative["exit_code"] not in (0, 1):
            raise RuntimeError("Seed check unavailable")
        if negative['passed']:
            return 'Probe passed the unmodified seed. Exercise the requested change directly.'
        return None

    return check

def prepared_box(repo,image):
    box=Sandbox(image)
    store=EnvironmentStore(Path.home()/"gflo-bench/envs")
    box.bind(prepare(store,"python-project",project=repo))
    return box


def public_suite(name):
    return solo.TEST+(["-k","not test_only_request_reaches_planner"] if name=="large" else [])


def build(folder,item,repo,cfg,report):
    case=CASES[item['case']]
    registry=read(engine.REGISTRY)
    store=Path.home()/'gflo-bench/envs'
    gpu_turn.step_aside()
    box=prepared_box(repo,cfg["image"])
    cfg=dict(cfg,budget_file=str(folder/'budget.json'),semantic_navigation=True)
    suite=public_suite(item['case'])
    if item['case']=='large':
        cfg['pytest_args']='tests -k "not test_only_request_reaches_planner"'
    if item["arm"] in ("factory","progressive"):
        direct=item["arm"]=="progressive"
        result=loop.run(case['request'],repo,folder/'engine',config=dict(cfg,specialists=not direct),progressive=direct,
                        probe_control=None if direct else probe_control(item["case"],repo,cfg["image"]),
                        registry=registry,client_for=client_for,run_steps=engine.queue_runner(folder/'state',store),
                        environment_store=store)
        if direct:
            report["route"]=result.get("route",{}).get("mode")
            report["proposal"]=result.get("progressive",{}).get("status")
        if result['status']!='delivered':
            return 'stopped'
        work=Path(result['integration'])
        report["gate"]="queue and QA" if direct else team.release_check(result,loop.git(work,"rev-parse","HEAD"))
    else:
        work=folder/'work'
        work.mkdir()
        archive=folder/'seed.tar'
        subprocess.run(['git','-C',repo,'archive','-o',archive,report['base']],check=True)
        subprocess.run(['tar','xf',archive,'-C',work],check=True)
        config=dict(modes.role_config(cfg,registry,'coder'),factory_role='solo')
        def event(row):
            with (folder/'events.jsonl').open('a') as f:
                print(json.dumps(row),file=f)
        with Budget.from_config(config).deadline():
            solo.solve(ModelWorker(config,box),work,case['request'],event,suite=lambda:suite)
    gpu_turn.step_aside()
    report['suite']=box.execute(work,suite,timeout=90,readonly=True)
    report['independent']=team.verify(work,case['oracle'],cfg['image'])
    report['regression']=team.verify(work,case['regression'],cfg['image'])
    # Compare public tests inside the sandbox, never open candidate files on the host.
    baseline={str(p.relative_to(repo/'tests')):p.read_text() for p in (repo/'tests').rglob('test_*.py')}
    report['tests']=team.verify(work,f"""from pathlib import Path
base={baseline!r}
tests=Path('tests')
assert all((tests/name).read_text()==source for name,source in base.items())
import ast
def has_test(p):
    tree=ast.parse(p.read_text())
    return any(isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith("test_")
               for n in ast.walk(tree))
assert any(str(p.relative_to(tests)) not in base and not p.is_symlink() and has_test(p)
           for p in tests.rglob('test_*.py'))
""",cfg['image'])
    passed=(not report['suite']['timed_out'] and report['suite']['exit_code']==0 and
            all(report[k]['passed'] for k in ('independent','regression','tests')))
    return 'verified' if passed else 'failed'


def attempt(folder,item,repo,cfg):
    start=time.time()
    report=dict(item,source=bench.source_digest(),base=loop.git(repo,'rev-parse','HEAD'),interventions=0)
    try:
        report['status']=build(folder,item,repo,cfg,report)
    except Exception as exc:
        report.update(status='error',error=type(exc).__name__)
        (folder/'error.txt').write_text(str(exc))
    end=time.time()
    report.update(seconds=end-start,active_seconds=end-start-gpu_turn.paused_between(start,end))
    save(folder/'result.json',report)


def freeze(out,cfg,items=None):
    manifest=out/'manifest.json'
    data=dict(source=bench.source_digest(),plan=items if items is not None else plan(),bases={},
              config={k:v for k,v in cfg.items() if k!='api_key_file'})
    for name,case in CASES.items():
        repo=out/'seeds'/name
        if not manifest.exists():
            if not repo.exists():
                seed(repo,name)
            gpu_turn.step_aside()
            public=prepared_box(repo,cfg['image']).execute(repo,public_suite(name),timeout=90,readonly=True)
            if public['timed_out'] or public['exit_code']:
                raise ValueError(f'Broken public suite for {name}')
            before=team.verify(repo,case['oracle'],cfg['image'])
            prior=team.verify(repo,case['regression'],cfg['image'])
            if before['passed'] or before['timed_out'] or not prior['passed']:
                raise ValueError(f'Invalid independent baseline for {name}')
        if loop.git(repo,'status','--porcelain','--ignored'):
            raise ValueError(f'Modified seed {name}')
        data['bases'][name]=loop.git(repo,'rev-parse','HEAD')
    if manifest.exists() and read(manifest)!=data:
        raise ValueError('Frozen inputs changed')
    save(manifest,data)
    return data


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('config',type=Path)
    parser.add_argument('--preflight',action='store_true')
    suites=parser.add_mutually_exclusive_group()
    suites.add_argument("--stress",action="store_true")
    suites.add_argument("--compare",action="store_true")
    args=parser.parse_args()
    items=None
    summarize=summary
    if args.compare:
        import comparison_trial, stress_trial
        app=CASES["new_app"]
        CASES.clear()
        CASES.update(pause_log=comparison_trial.pause_log(task,ROOT),telemetry=comparison_trial.telemetry(task),
                     recovery=stress_trial.cases(task)["recovery"],new_app=app)
        items=comparison_trial.plan(CASES)
        summarize=comparison_trial.summary
    if args.stress:
        import stress_trial
        large=CASES['large']
        CASES.clear()
        CASES.update(large=large,**stress_trial.cases(task))
    if not args.preflight and not os.getenv('GPU_LEASE_ID'):
        parser.error('run under gpu-lease')
    os.umask(0o077)
    out=args.out.resolve()
    out.mkdir(exist_ok=True,parents=True)
    cfg=bench.local_config(read(args.config))
    with (out/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        manifest=freeze(out,cfg,items)
        if args.preflight:
            print('Seeds validated',len(CASES),flush=True)
            return
        def run(folder,item):
            repo=out/'seeds'/item['case']
            if (bench.source_digest()!=manifest['source'] or loop.git(repo,'status','--porcelain','--ignored')
                    or loop.git(repo,'rev-parse','HEAD')!=manifest['bases'][item['case']]):
                raise ValueError('Source or seed drift')
            attempt(folder,item,repo,cfg)
        schedule(out,manifest["plan"],run,summarize,check=bench.require_local_service)


if __name__=='__main__':
    main()
