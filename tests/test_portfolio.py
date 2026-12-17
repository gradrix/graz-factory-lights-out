import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
import portfolio as p


class PortfolioTests(unittest.TestCase):
    def test_isolated_red_seeds(self):
        self.assertEqual(len(p.CASES),9)
        with tempfile.TemporaryDirectory() as tmp:
            for name, case in p.CASES.items():
                with self.subTest(name=name):
                    repo = Path(tmp)/name
                    p.seed(repo,name)
                    self.assertFalse((repo/'ops/factory/portfolio.py').exists())
                    self.assertFalse((repo/'tests/test_portfolio.py').exists())
                    if name=='large':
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
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(p,'prepare',return_value=None), \
                patch.object(p.Sandbox,'execute',return_value=dict(exit_code=0,timed_out=False)), \
                patch.object(p.team,'verify',return_value=dict(passed=False)), \
                patch.object(p.loop,'run',return_value=dict(status='stopped')) as factory, \
                patch.object(p.solo,'solve') as solo:
            out=Path(tmp)
            seed=out/'seed'
            p.seed(seed,'boundary')
            cfg=p.bench.local_config(dict(endpoint='http://127.0.0.1:18000',image=p.team.DEFAULT_IMAGE))
            for arm in ('solo','factory'):
                folder=out/arm
                folder.mkdir()
                p.attempt(folder,dict(case='boundary',arm=arm,repeat=0),seed,cfg)
                data=p.read(folder/'result.json')
                self.assertEqual(data['status'],'stopped' if arm=='factory' else 'failed',data)
            self.assertTrue(factory.called and solo.called)
            for call in (factory.call_args,solo.call_args):
                self.assertNotIn(p.CASES['boundary']['oracle'],str(call))
            self.assertEqual(factory.call_args.args[0],solo.call_args.args[2])

    def test_freeze_and_resume_reject_seed_drift(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(p.team,'verify',
                side_effect=lambda repo,code,image:dict(passed=code.startswith(p.VERSION),timed_out=False)):
            out=Path(tmp)
            cfg=p.bench.local_config(dict(endpoint='http://127.0.0.1:18000',image=p.team.DEFAULT_IMAGE,
                                          api_key_file='private'))
            p.freeze(out,cfg)
            self.assertNotIn('private',(out/'manifest.json').read_text())
            p.freeze(out,cfg)
            (out/'seeds/deploy/app.py').write_text('drift')
            with self.assertRaises(ValueError):
                p.freeze(out,cfg)
