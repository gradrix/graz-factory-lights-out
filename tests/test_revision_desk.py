import json
import tempfile
import unittest
from pathlib import Path
from ops.skilllab import revisions


class RevisionDesk(unittest.TestCase):
    def test_matched_previous_and_control(self):
        def cell(arm, scores):
            return dict(arm=arm, model='q', done=True, k=2, cell='test-'+arm, rows=[
                dict(arm=arm, task=t, trial=t+str(i), score=v, passed=v==1, tokens_in=10,
                     tokens_out=5, agent_s=20, skill_opened=True)
                for t,v in scores.items() for i in range(2)])
        cells = [cell('none',dict(a=0,b=0)),cell('old',dict(a=1,b=0)),cell('new',dict(a=0,b=1))]
        meta = {c['cell']:dict(protocol='p',names=['a','b'],revision=c['arm']) for c in cells}
        event = dict(arm='old',variant='new',previous='old',commit='abc',experiment='test')
        def check():
            return revisions.compare(event,cells,meta)[0]
        self.assertEqual(check()['changes'],dict(better=1,worse=1,same=0))
        self.assertEqual(check()['versions'][2]['tokens'],30)
        cells[-1]['rows'][0].update(tokens_in=30, trace=dict(selected=['dev'],test_after_read=True))
        for c in cells:
            for r in c['rows']:
                r['dims'] = {'behavior':r['score']}
        report = check()
        self.assertEqual(report['details'][0]['delta_tokens_in'],10)
        self.assertEqual(report['categories'],[dict(category='behavior',tasks=2,delta=0)])
        self.assertEqual(report['versions'][2]['signals']['tested'],1)
        cells[-1]['rows'].pop()
        self.assertNotIn('changes',check())
        meta['test-old']['protocol']='different'
        self.assertNotIn('changes',check())

    def test_trace_evidence_distinguishes_reference_from_later_test(self):
        from ops.skilllab.lab import trace_signals
        read = dict(function_name='read', arguments=dict(path='/root/.agents/skills/dev/SKILL.md'))
        test = dict(function_name='bash', arguments=dict(command='pytest -q'))
        def signals(*calls):
            return trace_signals([dict(tool_calls=[c]) for c in calls])
        self.assertEqual(signals(test,read), dict(selected=['dev'], test_after_read=False))
        self.assertTrue(signals(read,test)['test_after_read'])
        self.assertEqual(signals(dict(function_name='bash',arguments=dict(command='echo SKILL.md')))['selected'], [])

    def test_removal_screen_uses_variant_minus_full_and_omits_raw_text(self):
        from ops.skilllab.workbench import ablations
        experiment = dict(skill='dev',screen=['a','b'],k=3,results=dict(units={
            'i1':dict(removal_diff=-.25,low90=-.4,high90=0,text='private')}))
        report = ablations(experiment)
        self.assertEqual(report['units'][0]['delta'],-.25)
        self.assertNotIn('private',json.dumps(report))

    def test_forced_pair_has_separate_revision_report(self):
        from types import SimpleNamespace
        event = dict(variant='new',previous='old')
        view = SimpleNamespace(LAB=Path('.'),read_json=lambda p,d:dict(events=[event]))
        cells = [dict(arm=a,cell=a,model='q',k=3,rows=[]) for a in ('new','new+forced')]
        self.assertEqual([x['previous'] for x in revisions.reports(view,cells)],['old','old+forced'])

    def test_group_by_current_suite_archetype(self):
        old = dict(rows=[dict(task='skill2env/a',score=.5),dict(task='skill2env/b',score=1)])
        new = dict(rows=[dict(task='skill2env/a',score=1),dict(task='skill2env/b',score=.5)])
        result = revisions.diagnostics([old,new],['a','b'],{'a':'build','b':'build'})
        self.assertEqual(result['archetypes'],[dict(category='build',tasks=2,delta=0)])

    def test_archived_signals_are_bound_to_cell_and_trial(self):
        from ops.skilllab import revisions
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cell=root/'runs'/'example'
            trace=cell/'jobs/a/b/trial/agent/trajectory.json'
            trace.parent.mkdir(parents=True)
            steps=[dict(tool_calls=[dict(function_name='read',arguments=dict(path='/root/.agents/skills/a/SKILL.md'))])]
            trace.write_text(json.dumps(dict(steps=steps)))
            path=cell/'rows.jsonl'
            path.write_text('{"trial":"trial"}')
            revisions.index_traces(cell)
            rows=[dict(trial='trial')]
            revisions.attach_traces(cell,rows)
            self.assertEqual(rows[0]['trace']['selected'],['a'])
            self.assertEqual(path.read_text(),'{"trial":"trial"}')
            path.write_text('{"trial":"changed"}')
            other=[dict(trial='trial')]
            revisions.attach_traces(cell,other)
            self.assertNotIn('trace',other[0])

    def test_removed_item_compares_only_against_frozen_parent(self):
        from types import SimpleNamespace
        def cell(arm,value):
            return dict(cell=arm,arm=arm,model='local',done=True,k=2,rows=[
                dict(trial=t+str(i),task=t,arm=arm,score=value,passed=value==1,reward_valid=True,
                     tokens_in=10,tokens_out=20,skill_opened=False) for t in 'abcd' for i in range(2)])
        cells=[cell('none',0),cell('old+forced',0),cell('minus+forced',1)]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for c in cells:
                path=root/'runs'/c['cell']
                path.mkdir(parents=True)
                (path/'inputs.json').write_text(json.dumps(dict(protocol='p',names=list('abcd'),revision=c['arm'])))
            item=dict(previous='old+forced',revision='old+forced',unit='step 4')
            view=SimpleNamespace(LAB=root,read_json=lambda p,default:json.loads(p.read_text()) if p.exists() else default)
            side=path/'ablation.json'
            side.write_text(json.dumps(item))
            result=revisions.reports(view,cells)
            self.assertEqual(result[0]['delta']['diff'],1)
            side.write_text(json.dumps(dict(item,revision='stale')))
            self.assertFalse(revisions.reports(view,cells))
            for invalid in (['x'],dict(item,unit=[]),dict(item,unit='   ')):
                side.write_text(json.dumps(invalid))
                self.assertFalse(revisions.reports(view,cells))
