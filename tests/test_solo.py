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

    def test_large_codebase_probe_distinguishes_wrong_pairing(self):
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/factory'))
        self.addCleanup(sys.path.pop,0)
        import factory_bench
        case = json.loads((Path(factory_bench.__file__).parent/'controls/paired_cost.json').read_text())
        exec(case['regression'],{})
        original = factory_bench.summary
        def report(rows):
            basic = [r for r in rows if r['arm']=='basic']
            other = [r for r in rows if r['arm']=='specialists']
            paired = []
            for b in basic:
                key = (b.get('case'),b.get('repeat'))
                same = [r for r in rows if (r.get('case'),r.get('repeat'))==key]
                if (None not in key and len(same)==2 and any(r in other for r in same)
                        and all(r['status']=='verified' and not r['unmetered'] for r in same)):
                    paired.extend(same)
            x,y = [sum(r['tokens'] for r in paired if r['arm']==arm) for arm in ('basic','specialists')]
            return dict(original(rows),paired_cost=dict(comparable=len(paired)//2,basic_tokens=x,
                        specialists_tokens=y,savings_pct=round(100*(x-y)/x,2) if x else None))
        with patch.object(factory_bench,'summary',report):
            exec(case['oracle'],{})
        with patch.object(factory_bench,'summary',lambda rows: report([])):
            with self.assertRaises(AssertionError):
                exec(case['oracle'],{})
