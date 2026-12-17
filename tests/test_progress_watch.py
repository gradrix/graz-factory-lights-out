import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gflo.pi_atom import AtomWorker
from ops.factory import solo


class ProgressTests(unittest.TestCase):
    def test_atom_repeated_read_warns_then_returns_to_verification(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'workspace'
            root.mkdir()
            (root/'a').write_text('constant')
            worker=AtomWorker(dict(worker='scoped', model='fake',endpoint='http://127.0.0.1'),Mock())
            call=dict(id='read',type='function',function=dict(name='read',arguments='{"path":"a"}'))
            worker.request=Mock(return_value=dict(usage=dict(total_tokens=123),choices=[
                dict(message=dict(role='assistant',tool_calls=[call]))]))
            result=worker(root,dict(atom=dict(files=['a'], test_path='t'), objective='a', checks=[],max_turns=15),None,1)
            self.assertLess(worker.request.call_count,10)
            self.assertTrue(result['escalate_blocked'])
            self.assertIn('No new evidence',str(worker.request.call_args))
            self.assertEqual((root/'a').read_text(),'constant')

    def test_solo_must_not_finish_on_truncation_even_if_suite_green(self):
        worker=Mock()
        worker.chat_body.return_value=dict(max_tokens=250000)
        worker.request.return_value=dict(choices=[dict(finish_reason='length',
            message=dict(role='assistant',content=None))],usage={'completion_tokens':228639})
        worker.sandbox.execute.return_value=dict(exit_code=0)
        def pi(*args):
            yield dict(op='model',results=[])
            yield dict(op='done')
        events=[]
        with patch.object(solo,'pi',pi), self.assertRaises(solo.NeedsPlan):
            solo.solve(worker,Path('work'),'brief',events.append,turn_limit=6)
        self.assertEqual(worker.request.call_count,2)
        self.assertEqual(events[0]['completion_tokens'],228639)
        worker.sandbox.execute.assert_not_called()

    def test_only_settled_cycles_stop_and_new_evidence_always_reaches_agent(self):
        from gflo.progress import Progress
        from itertools import product
        for seq in product('ABC',repeat=6):
            tracker=Progress(lambda event: None)
            for x in seq:
                outcome=tracker.observe('read',dict(path=x),dict(text=x))
            self.assertEqual(outcome=='handoff',seq[:2]*3==seq,seq)
            if seq[-1] not in seq[:-1]:
                self.assertIsNone(outcome)
