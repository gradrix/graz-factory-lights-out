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
        cells[-1]['rows'].pop()
        self.assertNotIn('changes',check())
        meta['test-old']['protocol']='different'
        self.assertNotIn('changes',check())
