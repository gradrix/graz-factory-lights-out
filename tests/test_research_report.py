import unittest
from ops.factory.research_report import report


class Report(unittest.TestCase):
    def setUp(self):
        self.data = dict(name='Study', manifest='0'*64, baseline='a', arms=['a','b'],
                         planned=[['fixture','family',0]], rows=[])

    def test_missing_is_visible(self):
        result = report([self.data])[0]
        self.assertEqual(result['contrasts'][0]['missing'], 1)

    def test_unregistered_arm(self):
        self.data['rows'] = [dict(arm='unexpected')]
        with self.assertRaises(ValueError):
            report([self.data])

    def test_private_data_not_projected(self):
        self.data['rows'] = [dict(task='fixture', family='family', repeat=0, arm='a',
            passed=True, valid=True, score=1, critical=False, seconds=4, status='pass',
            tokens=123, read=None, private='private trace')]
        self.assertNotIn('private trace', str(report([self.data])))

    def test_partial_score_cannot_hide_a_missed_requirement(self):
        self.data['rows'] = [dict(task='fixture', family='family', repeat=0, arm='a',
            passed=True, valid=True, score=.5, critical=False, seconds=4, status='pass',
            tokens=123, read=None, dimensions=dict(a=1,b=0))]
        with self.assertRaises(ValueError):
            report([self.data])

    def test_sensitivity_retains_primary_and_excludes_arbitrary_content(self):
        study = self.data
        study['rows'] = [dict(task='fixture', family='family', repeat=0, arm='a',
            passed=False, valid=True, score=0, critical=False, seconds=4, status='miss',
            tokens=123, read=None, reason='worker_error', fence=True, secondary='pass')]
        result = report([study])[0]
        self.assertEqual(result['contrasts'][0]['arms']['a']['accepted'], 0)
        self.assertEqual(result['rows'][0]['secondary'], 'pass')
        for change in (dict(fence=False),dict(secondary='private trace'),dict(reason='pass')):
            with self.assertRaises(ValueError):
                report([study | dict(rows=[study['rows'][0] | change])])
