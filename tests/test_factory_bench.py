import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
import factory_bench as bench


class BenchTests(unittest.TestCase):
    cases = [dict(id='new', request='new contract',oracle='assert True')]
    base = dict(endpoint='http://127.0.0.1:18000',image='fake',api_key_file='private',
                roles={'qa':'codex:hosted'},mode='hybrid',review_model='codex:hosted')

    def test_local_only(self):
        config = bench.local_config(self.base)
        self.assertEqual(config['mode'],'local')
        self.assertNotIn('hosted',str(config))
        with self.assertRaises(ValueError):
            bench.local_config(dict(self.base,endpoint='https://invalid.example'))

    def test_validated_pairs(self):
        self.assertEqual([r['arm'] for r in bench.schedule(self.cases,2)],
                         ['basic','specialists','specialists','basic'])
        for bad in (self.cases*2, [], [dict(self.cases[0],oracle='print(1)')]):
            with self.assertRaises(ValueError):
                bench.schedule(bad,1)

    def test_denominator_includes_failures(self):
        row = dict(arm='basic',tokens=100,active_seconds=10,unmetered=0,status='verified')
        data = bench.summary([row,dict(row,status='error')])
        self.assertEqual(data['basic']['tokens_per_success'],200)
        self.assertEqual(data['basic']['verified_per_active_hour'],180)
        self.assertIsNone(data['specialists']['tokens_per_success'])
        self.assertIsNone(bench.summary([dict(row,unmetered=1)])['basic']['tokens_per_success'])

    def test_frozen_inputs_and_failures_retained(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bench,'evaluate',
                side_effect=[RuntimeError('stopped'),dict(status='verified')]):
            out = Path(tmp)/'trial'
            bench.run(out,self.cases,self.base,1)
            self.assertEqual(json.loads((out/'summary.json').read_text())['pairs']['specialists_only'],1)
            self.assertNotIn('private',(out/'manifest.json').read_text())
            self.assertEqual(json.loads((out/'cases.json').read_text()),self.cases)
            self.assertEqual([json.loads(r)['status'] for r in (out/'results.jsonl').read_text().splitlines()],
                             ['error','verified'])
            with self.assertRaises(FileExistsError):
                bench.run(out,self.cases,self.base,1)

    def test_only_request_reaches_planner(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bench.loop,'run',return_value={'status':'stopped'}) as run, \
                patch.object(bench.team,'verify',return_value=dict(passed=False,timed_out=False)):
            bench.evaluate(Path(tmp),self.cases[0],bench.local_config(self.base))
            self.assertNotIn('assert True',str(run.call_args))
