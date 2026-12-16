from pathlib import Path
import tempfile
import json
import unittest

from ops.factory import study


class StudyTests(unittest.TestCase):
    def test_require_new_completed_local_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lab = root/'lab'
            job = root/'control72/case-solo'
            job.mkdir(parents=True)
            result=job/'result.json'
            budget=job/'budget.json'
            result.write_text(json.dumps(dict(status='building')))
            calls = [dict(model='qwen4-35b',usage=dict(total_tokens=350,prompt_tokens=280))]
            budget.write_text(json.dumps(dict(calls=calls)))
            self.assertFalse(study.snapshot(root))
            result.write_text(json.dumps(dict(seconds=8,base='abc',independent=dict(passed=False,output='PRIVATE'),
                                             regression=dict(passed=True))))
            self.assertFalse(study.snapshot(root))
            for arm in ['skill','factory']:
                other=root/'control72'/('case-'+arm)
                other.mkdir()
                (other/'result.json').write_text(result.read_text())
                (other/'budget.json').write_text(budget.read_text())
            data=study.snapshot(root)
            self.assertEqual(len(data),3)
            for change in (dict(base='stale'),dict(missing=1),dict(regression=None)):
                mixed = dict(data)
                mixed['control72/case-solo'] = dict(mixed['control72/case-solo'],**change)
                self.assertFalse(study.matched(mixed))
            stopped = dict(data)
            stopped['control72/case-factory']=dict(status='error',base='abc',independent=None,regression=None)
            self.assertEqual(study.matched(stopped),stopped)
            self.assertNotIn('PRIVATE',str(data))
            self.assertEqual(data['control72/case-solo']['peak_prompt'],280)
            self.assertTrue(study.pending(lab,data))
            output=lab/study.key(data)
            output.mkdir(parents=True)
            (output/'started.json').touch()
            self.assertFalse(study.pending(lab,data))
            self.assertFalse(study.pending(lab,dict(other={})))
            budget.write_text(json.dumps(dict(calls=[dict(model='hosted')])))
            self.assertFalse(study.snapshot(root))

    def test_reject_invented_evidence(self):
        plan = dict.fromkeys(study.FIELDS, 'goal')
        plan['evidence']=['real']
        self.assertIsNone(study.check(plan,{'real':{}}))
        self.assertTrue(study.check(plan,{}))
        self.assertTrue(study.check(dict(plan,experiment=''),{'real':{}}))
        self.assertIn('experiment',study.check(dict(plan,experiment=['text']),{'real':{}}))
        schema=study.plan_schema({'real':{}})
        self.assertEqual(schema['properties']['evidence']['items']['enum'],['real'])
        self.assertEqual(schema['properties']['experiment']['type'],'string')
        self.assertEqual(set(schema['required']),set(study.FIELDS))
