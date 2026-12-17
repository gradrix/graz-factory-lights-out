import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
import comparison_trial
import factory_bench as bench
import portfolio


class AdmissionTests(unittest.TestCase):
    def test_outage_before_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.object(bench,'require_local_service',side_effect=ConnectionRefusedError), self.assertRaises(ConnectionRefusedError):
                portfolio.schedule(out,portfolio.plan(),lambda *_: self.fail('unexpected launch'),check=bench.require_local_service)
            self.assertEqual(list(out.iterdir()),[])

    def test_health(self):
        with patch('http.client.HTTPConnection') as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 503
            with self.assertRaises(RuntimeError):
                bench.require_local_service()
            response.status = 200
            bench.require_local_service()
            self.assertEqual(conn.return_value.close.call_count,2)

    def test_complete_and_usable(self):
        rows = [dict(item,calls=1,active_seconds=10,tokens=50,unmetered=0,
                     interventions=0,status='verified') for item in comparison_trial.plan(['x'])]
        rows[0].update(status='error',calls=0,tokens=0)
        rows[3].update(status='failed')
        rows[6].update(interventions=1)
        result = comparison_trial.summary(rows)
        self.assertEqual(result['finished_runs'],9)
        self.assertEqual(result['complete_triples'],3)
        self.assertEqual(result['unassisted_triples'],1)
        self.assertEqual(comparison_trial.summary(rows[:-1])['complete_triples'],2)
        self.assertIsNone(result[rows[0]['arm']]['tokens_per_success'])
        with self.assertRaises(ValueError):
            comparison_trial.summary(rows+[rows[0]])

    def test_mid_sweep_refusal_preserves_first_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            def first(folder,item):
                portfolio.save(folder/'result.json',dict(status='verified',active_seconds=1))
            with patch.object(bench,'require_local_service',side_effect=[None,ConnectionRefusedError]):
                with self.assertRaises(ConnectionRefusedError):
                    portfolio.schedule(out,portfolio.plan(),first,check=bench.require_local_service)
            self.assertEqual(len(list(out.glob('*/result.json'))),1)
            self.assertEqual(len([p for p in out.iterdir() if p.is_dir()]),1)

    def test_skill_outage_stops_before_relay(self):
        import subprocess
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'tasks').write_text('sample\n')
            (root/'cell.json').write_text('{}')
            lease=root/'lease'
            lease.write_text('#!/bin/bash\nwhile [[ "$1" != -- ]];do shift;done; shift; exec "$@"\n')
            lease.chmod(0o700)
            curl=root/'curl'
            curl.write_text('#!/bin/bash\nexit 7\n')
            curl.chmod(0o700)
            env=dict(os.environ,PATH=tmp+':'+os.environ['PATH'],HOME=tmp,SKILLS_LAB=tmp,
                     GPU_LEASE_BIN=str(lease),SKILLS_HOSTED='0')
            result=subprocess.run(['bash','ops/skilllab/cell.sh','--out',tmp,'--arm','none',
                                   '--tasks',root/'tasks'],env=env,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,76,result.stderr)
            self.assertFalse((root/'relay.log').exists())
            self.assertFalse((root/'done/sample').exists())
