"""Three-arm control on an existing, frozen GFLO repository. Never deploy the result."""
import argparse
import json
from pathlib import Path
import subprocess
import time

import engine
import factory_bench as bench
import loop
import modes
import solo
import team
from gflo.budget import Budget
from gflo.environment import EnvironmentStore
from gflo.hosted import client_for
from gflo.prepare import prepare
from gflo.sandbox import Sandbox
from gflo.worker import ModelWorker

HERE = Path(__file__).resolve().parent
FILTER = ['-k', 'not test_only_request_reaches_planner']
PUBLIC = 'tests/test_factory_bench.py'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('arm', choices=['solo','skill','factory'])
    for key in ('out','seed','config'):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    out, seed = args.out.resolve(), args.seed.resolve()
    out.mkdir(parents=True,exist_ok=False)
    base = loop.git(seed,'rev-parse','HEAD')
    if loop.git(seed,'status','--porcelain'):
        raise ValueError('Expected clean seed')
    case = json.loads((HERE/'controls/paired_cost.json').read_text())
    cfg = bench.local_config(json.loads(args.config.read_text()))
    store = Path.home()/'gflo-bench/envs'
    box = Sandbox()
    box.bind(prepare(EnvironmentStore(store),'python-project',project=seed))
    registry = json.loads(engine.REGISTRY.read_text())
    cfg.update(budget_file=str(out/'budget.json'),semantic_navigation=True,
               pytest_args=PUBLIC+' -k "not test_only_request_reaches_planner"')
    public = {p.relative_to(seed) for p in (seed/'tests').rglob('*.py')}
    work = out/'work'
    report = dict(base=base,arm=args.arm)
    def suite():
        added = sorted(str(p.relative_to(work)) for p in (work/'tests').rglob('test_*.py')
                       if p.relative_to(work) not in public and p.is_file() and p.resolve()==p)
        return solo.TEST[:-1]+[PUBLIC,*added,*FILTER]
    def event(row):
        with (out/'events.jsonl').open('a') as f:
            print(json.dumps(row),file=f)
    start = time.time()
    if args.arm=='factory':
        result = loop.run(case['request'],seed,out/'engine',config=cfg,registry=registry,client_for=client_for,
                          run_steps=engine.queue_runner(out/'state',store),environment_store=store)
        report['status'] = result['status']
        work = Path(result['integration']) if result.get('integration') else None
    else:
        work.mkdir()
        archive = out/'seed.tar'
        subprocess.run(['git','-C',seed,'archive','-o',archive,base],check=True)
        subprocess.run(['tar','xf',archive,'-C',work],check=True)
        config = modes.role_config(cfg,registry,'coder')
        config['factory_role']='solo'
        skill = (HERE/'skills/factory-solo/SKILL.md').read_text() if args.arm=='skill' else ''
        with Budget.from_config(config).deadline():
            solo.solve(ModelWorker(config,box),work,case['request'],event,skill,suite)
    report['seconds'] = time.time()-start
    if work:
        report['suite'] = box.execute(work,suite(),timeout=90,readonly=True)
        report['independent'] = team.verify(work,case['oracle'],cfg['image'])
        report['regression'] = team.verify(work,case['regression'],cfg['image'])
        report['status'] = 'verified' if (report['suite']['exit_code']==0 and report['independent']['passed']
            and report['regression']['passed']) else 'failed'
    (out/'result.json').write_text(json.dumps(report,indent=2))
    print(report['status'],report['seconds'])


if __name__=='__main__':
    main()
