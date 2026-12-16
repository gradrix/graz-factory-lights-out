import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from ops.factory import solo
from ops.factory.controls.report import comparison


class SoloTests(unittest.TestCase):
    def test_compaction_preserves_brief_and_skill(self):
        messages = [dict(role='system',content='skill'),dict(role='user',content='brief'),
                    dict(role='assistant',content='old results')]
        with patch.object(solo,'complete',return_value=dict(content='current state')):
            compact = solo.compact(Mock(), messages)
        self.assertEqual(compact[:2],messages[:2])
        self.assertEqual(compact[2]['content'],'current state')
        self.assertNotIn('old results',str(compact))

    def test_repair_only_observes_public_results(self):
        worker = Mock()
        worker.chat_body.return_value = dict(max_tokens=100000)
        worker.request.return_value = dict(choices=[dict(message=dict(role='assistant',content='done'))])
        worker.sandbox.execute.side_effect = [dict(exit_code=1,output='public failure'),dict(exit_code=0)]
        prompts = []
        def pi(messages,record,tools):
            prompts.append(str(messages))
            yield dict(op='model',results=[])
            yield dict(op='done')
        with patch.object(solo,'pi',pi), patch.object(solo.gpu_turn,'step_aside'):
            solo.solve(worker,Path('work'),'brief',Mock(),'skill')
        self.assertEqual(len(prompts),2)
        self.assertIn('skill',prompts[0])
        self.assertIn('public failure',prompts[1])

    def test_report_includes_failures_and_unmetered_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for arm in ('solo','skill'):
                folder=root/('bulk_close-'+arm)
                folder.mkdir()
                (folder/'budget.json').write_text(json.dumps(dict(calls=[dict(usage=None)])))
                (folder/'result.json').write_text(json.dumps(dict(base='seed',independent=dict(passed=True),
                                                                regression=dict(passed=arm=='solo'))))
            row = next(comparison(root))
            self.assertFalse(row['matched_base'])
            self.assertEqual(row['arms']['skill']['status'],'failed')
            self.assertEqual(row['arms']['solo']['missing'],1)
            self.assertEqual(row['arms']['factory']['status'],'incomplete')
