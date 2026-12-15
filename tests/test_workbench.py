import json
import tempfile
import unittest
from pathlib import Path
from ops.skilllab import evidence


class Evidence(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(arm=a, task=str(t), score=1, passed=True, tokens_in=100,
                          tokens_out=100 if a == 'none' else 50, skill_opened=False)
                     for a in ('none', 'test') for t in range(24) for _ in range(3)]

    def test_efficiency_requires_complete_evidence(self):
        report = evidence.assess(self.rows, 'test', 3)
        self.assertEqual(report['finding'], 'Efficiency candidate')
        self.assertEqual(report['tokens_per_success'], [200, 150])
        self.rows[0]['reward_valid'] = False
        self.assertEqual(evidence.assess(self.rows, 'test', 3)['finding'], 'Incomplete')

    def test_regression(self):
        for r in self.rows:
            if r['arm']=='test':
                r.update(score=0, passed=False)
        self.assertEqual(evidence.assess(self.rows, 'test', 3)['finding'], 'Regression')

    def test_frozen(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'manifest.json'
            evidence.freeze(p, {'k':3})
            evidence.freeze(p, {'k':3})
            with self.assertRaises(ValueError):
                evidence.freeze(p, {'k':2})

    def test_components(self):
        from ops.skilllab.components import variants
        self.assertEqual(variants('one', ['a']), {'one': ['a']})
        arms = variants('pair', ['a', 'b', 'c'])
        self.assertEqual(arms['pair-without-b'], ['a', 'c'])
        self.assertEqual(arms['pair-only-b'], ['b'])
        self.assertEqual(len(variants('pair', ['a','b'])), 3)

    def test_partial_usage(self):
        from ops.factory.replay import coder_tokens
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/'a/attempts/b/trajectory.jsonl'
            f.parent.mkdir(parents=True)
            usage = dict(prompt_tokens=5, completion_tokens=5)
            for second in (usage, {}):
                f.write_text(''.join(json.dumps(dict(event='response',body=dict(usage=u)))+'\n' for u in (usage,second)))
                self.assertEqual(coder_tokens(d)['usage_complete'], bool(second))
