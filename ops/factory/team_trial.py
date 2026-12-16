"""Private, local-only Factory integration trial. Run under a Factory GPU lease on the rig."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import loop
import engine
import team
from gflo.hosted import client_for

REQUEST = """Build a Python 3.11 standard-library command line tool for sensor readings. Keep the existing version function.
Use four incremental atoms with tests: CSV parsing, UTC aggregation, JSON CLI, atomic export.
The command is python readings.py INPUT.csv [--output FILE]. CSV header must be exactly sensor,timestamp,value.
Trim sensor names, reject empty names. Require ISO timestamps with an explicit UTC offset or Z and finite numeric
values. Reject duplicate (trimmed sensor, same instant), including equivalent offsets. Group by UTC calendar
date and trimmed sensor. Emit a JSON array sorted by date then sensor. Each entry has exactly date (YYYY-MM-DD),
sensor, count (integer), and mean (number rounded to two decimals, decimal half up). Header alone => [].
Success exits 0 and prints JSON to stdout unless --output is supplied, in which case replace the file atomically
and leave stdout empty. Invalid content exits 2 with nonempty stderr, no stdout, and leaves prior output intact.
No extra dependencies. Include public CLI tests. Use the actual script path when running from another directory."""

# Independent checks held outside the generated project, never supplied to any model.
ORACLE = r'''
import tempfile, subprocess, sys, json
from pathlib import Path
with tempfile.TemporaryDirectory() as d:
    src, dest = Path(d)/'data.csv', Path(d)/'report.json'
    def run(rows, export=False, header='sensor,timestamp,value'):
        src.write_text(header+'\n'+rows)
        args = [sys.executable,'/workspace/readings.py',str(src)]
        return subprocess.run(args+(['--output', str(dest)] if export else []), cwd=d,
                              capture_output=True, text=True, timeout=5)
    assert json.loads(run('').stdout)==[]
    rows = ' B ,2026-03-01T01:00:00+02:00,1.00\nB,2026-02-28T22:00:00Z,1.01\n"room,a",2026-02-28T00:00:00Z,-2\nA,2026-02-28T00:00:00Z,7\n'
    expected = [dict(date='2026-02-28',sensor=s,count=n,mean=m) for s,n,m in [('A',1,7),('B',2,1.01),('room,a',1,-2)]]
    ok = run(rows)
    assert ok.returncode==0 and json.loads(ok.stdout)==expected, ok
    dest.write_text('old')
    exported = run(rows,True)
    assert exported.returncode==0 and not exported.stdout and json.loads(dest.read_text())==expected
    for bad in ['   ,2026-01-01T00:00:00Z,0','B,2026-02-28T23:00:00Z,8','A,2026-01-01T00:00:00,0',
                'A,2026-01-01T00:00:00Z,NaN','A,2026-01-01T00:00:00Z,inf','short,row']:
        dest.write_text('keep')
        result = run(rows+bad,True)
        assert result.returncode==2 and result.stderr and not result.stdout and dest.read_text()=='keep', result
    assert run('',header='sensor,value,timestamp').returncode==2
'''

def trial(out, config, case='csv'):
    request, oracle = REQUEST, ORACLE
    if case == 'service':
        import service_trial
        request, oracle = service_trial.REQUEST, service_trial.ORACLE
    out.mkdir(parents=True, exist_ok=True)
    identity = out/'case'
    if identity.exists() and identity.read_text() != case:
        raise ValueError('Use a separate output directory for each case')
    identity.write_text(case)
    repo = out/'repo'
    if not repo.exists():
        (repo/'tests').mkdir(parents=True)
        (repo/'readings.py').write_text('def version():\n    return "1"\n')
        (repo/'tests/test_version.py').write_text('import readings\n\ndef test_version():\n    assert readings.version()=="1"\n')
        (repo/'pyproject.toml').write_text('[project]\nname="readings"\nversion="1.0"\nrequires-python=">=3.11"\ndependencies=[]\n')
        for args in (['init','-q'], ['add','.'], ['-c','user.name=trial','-c','user.email=test@example.invalid','commit','-qm','seed']):
            subprocess.run(['git',*args], cwd=repo, check=True)
    envs = Path.home()/'gflo-bench/envs'
    result = loop.run(request, repo, out/'engine', config=config, registry=json.loads(engine.REGISTRY.read_text()),
                      client_for=client_for, run_steps=engine.queue_runner(out/'state',envs), environment_store=envs)
    if result['status'] != 'delivered':
        raise RuntimeError(result['status'])
    team.release_check(result,loop.git(result['integration'], 'rev-parse', 'HEAD'))
    report = team.verify(result['integration'], oracle, config['image'])
    (out/'independent.json').write_text(json.dumps(report,indent=2))
    if not report['passed']:
        raise RuntimeError('independent checks failed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('config', type=Path)
    parser.add_argument('--case',choices=('csv','service'), default='csv')
    args = parser.parse_args()
    base = json.loads(args.config.read_text())
    config = {k:base[k] for k in ('image','endpoint','api_key_file','reasoning','role_reasoning','sampling','max_tokens','thinking_budget') if k in base}
    if config['endpoint'] != 'http://127.0.0.1:18000':
        sys.exit('Requires the local rig endpoint')
    config.update(mode='local',model='qwen4-35b',loop='atoms',worker='pi',specialists=True,public_docs=True,
                  use_server_context=True,
                  references=[dict(reference='python.decimal',find='ROUND_HALF_UP')],
                  request_budget=dict(seconds=5400,max_calls=100))
    if args.case == 'service':
        config['references'] = [dict(reference='python.threading', find='Lock objects')]
    trial(args.out.resolve(), config, args.case)
