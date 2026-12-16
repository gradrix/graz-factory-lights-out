import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
import project_run as project
import engine
import loop


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.case = dict(request='Two features',oracle='assert private_check')
        self.config = dict(model='q',image='fixture',mode='local',worker='pi')
        self.registry = dict(models={'q':dict(reasoning='high')})
        self.planner = Mock()
        self.planner.request.return_value = dict(choices=[dict(message=dict(content=json.dumps(
            dict(milestones=['first','second']))))])
        self.verify = Mock(side_effect=[dict(passed=False,timed_out=False),dict(passed=True)])
        self.inputs = []

    def build(self):
        return project.build(self.root,self.case,self.config,self.registry,lambda *a:self.planner,
                             self.execute,self.verify)

    def execute(self,text,work,out,**kwargs):
        self.inputs.append((text,kwargs['config']['budget_file']))
        record = engine.Record(out)
        dest = out/'integration'
        loop.git(work,'clone','-q',str(work),str(dest))
        (dest/'app.py').write_text(str(len(self.inputs)))
        loop.git(dest,'-c','user.name=test','-c','user.email=t@local','commit','-qam','change')
        head = loop.git(dest,'rev-parse','HEAD')
        record.save('verification',dict(commit=head,criteria=['criterion']),integration=str(dest),
                    final=dict(commit=head,decision='accept'),status='delivered')
        return record.data

    def test_persistent_milestones_without_holdout_leak_or_rebuild(self):
        result = self.build()
        self.assertEqual(result['status'],'verified')
        self.assertEqual(len(result['memory']),2)
        self.assertIn(result['memory'][0]['commit'],self.inputs[1][0])
        self.assertEqual(result['memory'][0]['files'],['app.py'])
        self.assertEqual(self.inputs[0][1],self.inputs[1][1])
        self.assertNotIn('private_check',str(self.inputs)+str(self.planner.request.call_args))
        self.assertEqual(self.build()['status'],'verified')
        self.assertEqual(len(self.inputs),2)
        self.planner.request.assert_called_once()
        self.assertEqual(self.verify.call_count,2)
        self.case['oracle']='assert replaced'
        with self.assertRaises(ValueError):
            self.build()

    def test_extension_keeps_prior_probe_out_of_planning_and_gates_on_both(self):
        import hashlib
        digest = hashlib.sha256(self.case['oracle'].encode()).hexdigest()
        self.verify.side_effect = [dict(passed=False,timed_out=False),dict(passed=True,digest=digest)]
        parent = self.build()
        child = self.root/'child'
        verify = Mock(side_effect=[dict(passed=False,timed_out=False),dict(passed=True),dict(passed=False)])
        result = project.build(child,dict(request='extend',oracle='assert extension'),self.config,self.registry,
                    lambda *a:self.planner,self.execute,verify,parent=self.root,prior_case=self.case)
        self.assertEqual(result['status'],'failed_holdout')
        self.assertEqual(result['base'],parent['memory'][-1]['commit'])
        self.assertIn(result['base'],self.inputs[-1][0])
        self.assertNotIn('private_check',str(self.inputs)+str(self.planner.request.call_args))
        self.assertNotIn('assert extension',str(self.inputs)+str(self.planner.request.call_args))
        self.assertEqual(loop.git(child/'repo','remote'),'')
        with self.assertRaises(ValueError):
            project.inherit(child,self.root,dict(oracle='changed'))

    def test_stopped_stage_does_not_promote_or_continue(self):
        self.execute = Mock(return_value=dict(status='stopped'))
        data = self.build()
        self.assertEqual((data['blocked'],data['status']),(0,'stopped'))
        self.execute.assert_called_once()
        self.verify.assert_called_once()

    def test_rejects_bad_outline_and_hosted_slots(self):
        for value in [None,{},dict(milestones=[]),dict(milestones=['x','x'])]:
            self.assertTrue(project.check_outline(value))
        self.config['roles']={'qa':'codex:hosted'}
        with self.assertRaises(ValueError):
            self.build()
        self.planner.request.assert_not_called()
