import json
from pathlib import Path
import tempfile
import unittest

from ops.factory import rolepairs
from ops.skilllab import evidence


class RolePairs(unittest.TestCase):
    def test_decision_errors_and_misplaced_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root/'skill'
            skill.mkdir()
            (skill/'SKILL.md').write_text('Check')
            def run(item, config, folder):
                return dict(label=item['label'], decision='pass' if 'skill_file' in config else 'repair')
            args = (root/'paired', 'qa', {'model':'local'}, skill, 2,
                    {'a':dict(label='correct'), 'b':dict(label='defective')}, run)
            report = rolepairs.pairs(*args)
            self.assertFalse(report['comparison']['safety_assessed'])
            self.assertEqual(report['review_errors']['skill']['defects_not_caught'], dict(errors=2,total=2))
            self.assertEqual(report['review_errors']['none']['valid_not_accepted'], dict(errors=2,total=2))
            (root/'paired/1-0-none/measurement.json').replace(root/'paired/0-0-none/measurement.json')
            with self.assertRaisesRegex(ValueError, 'Mismatched paired receipt'):
                rolepairs.pairs(*args)

    def test_scoring(self):
        for label, decision, expected in [('correct','pass',1), ('defective','pass',0), ('defective','repair',1)]:
            self.assertEqual(rolepairs.score('qa', dict(label=label, decision=decision)), expected)
        self.assertAlmostEqual(rolepairs.score('planner',dict(file_precision=1,file_recall=.5)),2/3)
        self.assertEqual(rolepairs.score('researcher',dict(correct=False)),0)
        self.assertEqual(rolepairs.score('delivery',dict(status='delivered', verification=None)),0)
        self.assertEqual(rolepairs.score('delivery',dict(status='delivered',verification={'commit':'x'})),1)

    def test_invalid_configuration(self):
        for config in [dict(model='x', review_model='codex:y'), dict(model='x', worker='codex'),
                       dict(model='x', mode='hybrid'), dict(model='x',roles={'qa':'codex:z'})]:
            with self.assertRaises(ValueError):
                evidence.local_only(config)

    def test_alternating_replay_resume_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root/'skill'
            skill.mkdir()
            (skill/'SKILL.md').write_text('Check')
            seen = []
            def run(item, config, folder):
                self.assertNotIn('skill_evidence', config)
                seen.append(('skill_file' in config,config['sampling']['seed']))
                return dict(scored=True, correct=True)
            args = (root/'paired', 'researcher', {'model':'qwen4-35b','skill_evidence':[{}]}, skill, 2, {'x':{},'y':{}}, run)
            report = rolepairs.pairs(*args)
            self.assertEqual(report['score']['tasks'],2)
            self.assertEqual(report['comparison']['pairs'], 4)
            self.assertEqual(report['comparison']['verdict'], 'inconclusive')
            self.assertEqual(seen, [(False,0),(True,0),(True,0),(False,0),(True,1),(False,1),(False,1),(True,1)])
            rolepairs.pairs(*args)
            self.assertEqual(len(seen),8)
            (skill/'SKILL.md').write_text('Changed')
            with self.assertRaises(ValueError):
                rolepairs.pairs(*args)

    def test_priority_and_pending(self):
        from ops.skilllab import labplan
        with tempfile.TemporaryDirectory() as d:
            for name, stage, priority in [('search','search',1),('confirm','heldout',1),('manual','search',2)]:
                labplan.save(d, dict(name=name,stage=stage,priority=priority,created=1))
            self.assertEqual([x['name'] for x in labplan.pending(d)], ['manual','confirm','search'])

    def test_reserved_tasks_are_never_screened(self):
        from ops.skilllab.labplan import reserve_holdout
        pool = ['a','b','c','d','e']
        rest, fresh = reserve_holdout(pool, 2, 'seed')
        self.assertEqual(len(fresh),2)
        self.assertFalse(set(rest)&set(fresh))
        self.assertEqual(sorted(rest+fresh),pool)
        self.assertEqual(reserve_holdout(pool,2,'seed')[1],fresh)

    def test_small_sample(self):
        rows = [dict(task='only', arm=a, score=int(a=='none'), passed=a=='none',skill_opened=False)
                for a in ('none','skill') for _ in range(2)]
        self.assertEqual(evidence.assess(rows,'skill',2)['finding'],'Pilot only')

    def test_partial_pairs_are_not_winners(self):
        from ops.skilllab.workbench import comparison
        def cell(a,n):
            return dict(arm=a, k=2, done=True, rows=[dict(arm=a, task=str(t), score=1, passed=True,
                        skill_opened=False) for t in range(n) for _ in range(2)])
        r = comparison(cell('none',5),cell('skill',4),{},False)
        self.assertEqual(r['finding'],'Unverified inputs')
        self.assertEqual(r['score']['tasks'],4)

    def test_incomplete_cost_and_duplicate_trials(self):
        rows = [dict(task=str(t), trial=f'{t}-{i}', arm=a, score=1, passed=True, skill_opened=False,
                     tokens_in=12, tokens_out=15) for a in ('none','skill') for t in range(3) for i in range(2)]
        rows[0]['trial']=rows[1]['trial']
        self.assertEqual(evidence.assess(rows,'skill',2)['finding'],'Incomplete')
        rows[0]['trial']='original'
        rows[0]['tokens_out']=0
        self.assertNotIn('tokens_per_success',evidence.assess(rows,'skill',2))

    def test_paused(self):
        from ops.skilllab import labplan
        with tempfile.TemporaryDirectory() as d:
            labplan.save(d, dict(name='deferred',stage='search',paused=True))
            self.assertEqual(labplan.pending(d),[])

    def test_delivery_preserves_roles(self):
        registry = {'models':{'c':{'sampling':{'temperature':.9}},'p':{}}}
        cfg = rolepairs.configuration('delivery',dict(model='c', roles={'planner':'p'},sampling='recommended'),registry)
        self.assertEqual(cfg['roles']['planner'],'p')
        self.assertEqual(cfg['sampling']['temperature'],.9)

    def test_promotion_needs_the_tested_single_revision(self):
        from ops.skilllab.labplan import publication_block
        with tempfile.TemporaryDirectory() as d:
            skill = Path(d)
            f = skill/'SKILL.md'
            f.write_text('old')
            rev = evidence.digest([evidence.tree(skill)])
            x = {'results':{s:{'test':{'revision':rev}} for s in ('search','heldout')}}
            self.assertFalse(publication_block(x,'test',[skill]))
            self.assertTrue(publication_block(x,'test',[skill,skill]))
            self.assertTrue(publication_block(dict(x,research_only=True),'test',[skill]))
            f.write_text('new')
            self.assertTrue(publication_block(x,'test',[skill]))

    def test_delivery_preserves_defaults_with_distinct_coder(self):
        from ops.factory.modes import resolve
        registry = {'models':{'c':{}, 'p':{}}}
        base = dict(model='p',roles={'coder':'c'})
        cfg = rolepairs.configuration('delivery',base,registry)
        self.assertEqual(resolve(base,registry),resolve(cfg,registry))

    def test_qa_effort_follows_role(self):
        cfg = rolepairs.configuration('qa',dict(model='x'),{'models':{'x':{'reasoning':'high'}}})
        self.assertEqual(cfg['review_reasoning'],'high')
