import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
import portfolio as p
import stress_trial
import comparison_trial
from unittest.mock import patch


class PortfolioTests(unittest.TestCase):
    def test_probe_controls_require_both_results_and_do_not_mutate_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)/'seed'
            p.seed(repo, 'boundary')
            control = p.probe_control('boundary', repo, 'image')
            self.assertIsNone(p.probe_control('large', repo, 'image'))
            good = dict(passed=True, exit_code=0, timed_out=False)
            bad = dict(passed=False, exit_code=1, timed_out=False)
            for results, expected in [([bad], 'known-good'), ([good, good], 'unmodified'),
                                      ([good, bad], None)]:
                with patch.object(p.team, 'verify', side_effect=results) as verify:
                    problem = control('assert something')
                    if expected:
                        self.assertIn(expected, problem)
                    else:
                        self.assertIsNone(problem)
                    self.assertEqual(verify.call_count, len(results))
            for failure in (dict(bad, timed_out=True), dict(bad, exit_code=125)):
                with patch.object(p.team, 'verify', side_effect=[good, failure]):
                    with self.assertRaises(RuntimeError):
                        control('assert something')
            self.assertEqual(p.loop.git(repo, 'status', '--porcelain'), '')

    def test_isolated_red_seeds(self):
        self.assertEqual(len(p.CASES),9)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(p.CASES,stress_trial.cases(p.task),
                pause_log=comparison_trial.pause_log(p.task,p.ROOT),telemetry=comparison_trial.telemetry(p.task)):
            for name, case in p.CASES.items():
                with self.subTest(name=name):
                    repo = Path(tmp)/name
                    p.seed(repo,name)
                    self.assertFalse((repo/'ops/factory/portfolio.py').exists())
                    self.assertFalse((repo/'tests/test_portfolio.py').exists())
                    if name=='large':
                        self.assertTrue((repo/"ops/models/registry.json").is_file())
                        self.assertGreater(len(list(repo.rglob('*.py'))),80)
                    for key in ('regression','oracle'):
                        code = case[key]
                        self.assertIsNone(p.team.check_probe(dict(probe=code)))
                        result = subprocess.run([sys.executable,'-B','-c',code],cwd=repo,
                                                capture_output=True,text=True,env={'HOME':'/tmp'})
                        self.assertEqual(result.returncode==0,key=='regression',result.stderr)
                        self.assertNotIn('SyntaxError',result.stderr)

    def test_interrupted_schedule(self):
        plan=p.plan()
        self.assertEqual(len(plan),36)
        self.assertEqual([x['arm'] for x in plan if x['case']=='boundary'],
                         ['solo','factory','factory','solo'])
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            launched=[]
            def run(folder,item):
                launched.append(item)
                if len(launched)==2:
                    raise KeyboardInterrupt
                p.save(folder/'result.json',dict(status='verified',active_seconds=10))
            with self.assertRaises(KeyboardInterrupt):
                p.schedule(out,plan,run)
            p.schedule(out,plan,run)
            self.assertEqual(launched,plan)
            rows=json.loads((out/'summary.json').read_text())
            self.assertEqual(rows['pairs']['solo_only'],1)
            self.assertEqual(rows['pairs']['both'],17)
            self.assertEqual(rows['factory']['attempted'],18)
            self.assertIsNone(rows['factory']['tokens_per_success'])
            self.assertEqual(rows['interventions'],1)

    def test_seed_and_oracle_outside_both_workspaces(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p,'prepare',return_value=None), \
                patch.object(p.Sandbox,'execute',return_value=dict(exit_code=0,timed_out=False)), \
                patch.object(p.team,'verify',return_value=dict(passed=False)), \
                patch.object(p.loop,'run',return_value=dict(status='stopped')) as factory, \
                patch.object(p.solo,'solve') as solo:
            out=Path(tmp)
            seed=out/'seed'
            p.seed(seed,'boundary')
            cfg=p.bench.local_config(dict(endpoint='http://127.0.0.1:18000',image=p.team.DEFAULT_IMAGE))
            for arm in ('solo','factory','progressive'):
                folder=out/arm
                folder.mkdir()
                p.attempt(folder,dict(case='boundary',arm=arm,repeat=0),seed,cfg)
                data=p.read(folder/'result.json')
                self.assertEqual(data['status'],'failed' if arm=='solo' else 'stopped',data)
            self.assertTrue(factory.called and solo.called)
            self.assertEqual([c.kwargs['progressive'] for c in factory.call_args_list],[False,True])
            self.assertEqual([c.kwargs['config']['specialists'] for c in factory.call_args_list],[True,False])
            for call in (factory.call_args,solo.call_args):
                self.assertNotIn(p.CASES['boundary']['oracle'],str(call))
            self.assertEqual(factory.call_args.args[0],solo.call_args.args[2])

    def test_freeze_and_resume_reject_seed_drift(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p,'prepared_box') as box, patch.object(p.team,'verify',
                side_effect=lambda repo,code,image:dict(passed=code.startswith(p.VERSION),timed_out=False)):
            out=Path(tmp)
            box.return_value.execute.return_value=dict(exit_code=0,timed_out=False)
            cfg=p.bench.local_config(dict(endpoint='http://127.0.0.1:18000',image=p.team.DEFAULT_IMAGE,
                                          api_key_file='private'))
            p.freeze(out,cfg)
            self.assertNotIn('private',(out/'manifest.json').read_text())
            p.freeze(out,cfg)
            (out/'seeds/deploy/app.py').write_text('drift')
            with self.assertRaises(ValueError):
                p.freeze(out,cfg)

    def test_timing_and_invalid_historical_seed(self):
        import study
        row=dict(seconds=14,active_seconds=10,base='a',source='b',independent=True,regression=True)
        call=dict(started=1,finished=9,role='qa',usage=dict(prompt_tokens=21,completion_tokens=8))
        self.assertEqual(study.profile([call],row),dict(prompt=21,generated=8,reasoning=None,
                         generated_by_role={'qa':8},paused_s=4,call_wall_s=8,outside_calls_s=6))
        self.assertNotIn('call_wall_s',study.profile([call,call],row))
        names={f'control{n}/large-r0-{arm}':row for n in (78,79) for arm in ('solo','factory')}
        self.assertEqual(set(study.matched(names)),{k for k in names if k.startswith('control79/')})

    def test_retry_only_temporary_local_failures(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cell=root/'cell'
            sleep=root/'sleep'
            sleep.write_text('#!/bin/sh\nexit 0\n')
            sleep.chmod(0o700)
            env=dict(SKILLS_LAB=tmp,PATH=tmp+':'+os.environ['PATH'])
            def run():
                return subprocess.run(['bash',p.ROOT/'ops/skilllab/resume.sh',cell,'--out',tmp],
                                      env=env,cwd=tmp,capture_output=True,timeout=5).returncode
            for status,attempts in [(75,4),(76,1),(0,1)]:
                cell.write_text(f'echo x >> count; exit {status}')
                (root/'count').write_text('')
                self.assertEqual(run(),status)
                self.assertEqual(len((root/'count').read_text().splitlines()),attempts)
            (root/'STOP').touch()
            self.assertEqual(run(),130)

    def test_crash_after_successful_send(self):
        case=stress_trial.cases(p.task)['recovery']
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp)
            (repo/'store.py').write_text("""import json
def add(path,job):
    jobs=json.loads(path.read_text()) if path.exists() else []
    if not any(j['id']==job['id'] for j in jobs):
        path.write_text(json.dumps(jobs+[job]))
""")
            for eager in (True,False):
                (repo/'delivery.py').write_text(f"""import json
def drain(path,send):
    jobs=json.loads(path.read_text()) if path.exists() else []
    if not isinstance(jobs,list) or any(not isinstance(j,dict) or 'id' not in j for j in jobs):
        raise ValueError
    try:
        while jobs:
            send(jobs[0])
            jobs.pop(0)
            if {eager}: path.write_text(json.dumps(jobs))
    finally:
        path.write_text(json.dumps(jobs))
""")
                result=subprocess.run([sys.executable,'-B','-c',case['oracle']],cwd=repo,
                                      env={'PYTHONDONTWRITEBYTECODE':'1'},capture_output=True,timeout=20)
                self.assertEqual(result.returncode==0,eager,result.stderr)
                if not eager:
                    self.assertIn(b'AssertionError',result.stderr)

    def test_shadow_never_trains_on_same_case_or_another_source(self):
        import routing_trial
        features=dict(a=(1,),b=(2,),c=(4,))
        rows={}
        for name,repeat in [('a',0),('b',0),('c',0),('a',1)]:
            for arm in ('solo','factory'):
                rows[f'control79/{name}-r{repeat}-{arm}']=dict(status='verified',tokens=7,
                    source='foreign' if name=='b' else 'fixed',interventions=0,
                    active_seconds=1 if (arm=='solo')==(name=='a') else 2)
        result=routing_trial.evaluate(rows,features)
        self.assertEqual(result['control79/a']['choice'],'factory')
        self.assertEqual(result['control79/a']['neighbor'],'c')
        rows['control79/c-r0-solo']['interventions']=1
        self.assertFalse(routing_trial.evaluate(rows,features))

    def test_rotated_three_arm_cost_includes_failures(self):
        plan=comparison_trial.plan(['one','two'])
        self.assertEqual(len(plan),18)
        for offset in range(6):
            self.assertEqual({row['arm'] for row in plan[offset::6]},set(comparison_trial.ARMS))
        rows=[dict(arm='factory',status=status,interventions=0,active_seconds=7,tokens=12,unmetered=0)
              for status in ('verified','failed','stopped')]
        result=comparison_trial.summary(rows)
        self.assertEqual(result['factory']['active_seconds_per_success'],21)
        self.assertEqual(result['factory']['tokens_per_success'],36)
        self.assertIsNone(result['progressive']['tokens_per_success'])
