import unittest

from ops.skilllab import qualification as q


def pair(task, repeat=0, family=None, a=False, b=True):
    return [dict(task=task, family=family or task, repeat=repeat, arm=arm,
                 valid=True, passed=p, critical=False, seconds=s, score=float(p))
            for arm, p, s in [('a', a, 100), ('b', b, 80)]]


class Qualification(unittest.TestCase):
    def test_equal_task_weight_and_cluster_interval(self):
        rows = pair('x') + pair('x', 1) + pair('y', a=True, b=False)
        r = q.compare(rows, 'a', 'b')
        self.assertEqual((r['pairs'], r['wins'], r['losses']), (3, 2, 1))
        self.assertEqual((r['delta'], r['low'], r['high']), (0, -1, 1))
        self.assertEqual(r['verdict'], 'inconclusive')
        self.assertEqual(q.compare(rows[::-1], 'a', 'b'), r)
        for row in rows:
            row['family'] = 'one'
        self.assertIsNone(q.compare(rows, 'a', 'b')['low'])

    def test_denominators(self):
        rows = pair('x') + pair('y') + pair('z')[:1]
        rows[3]['valid'] = False
        r = q.aa(rows, 'a', 'b', planned=[(t, t, 0) for t in 'xyzw'])
        self.assertEqual((r['missing'], r['invalid'], r['pairs']), (2, 1, 1))
        self.assertEqual(r['flip_rate'], 1)
        self.assertEqual(r['arms']['b']['all_assigned_rate'], .25)
        self.assertEqual(r['seconds_range'], [-20, -20])
        self.assertIsNone(r['tokens_range'])
        self.assertIsNone(q.compare([], 'a', 'b')['delta'])

    def test_corrupt_rows(self):
        rows = pair('x')
        for change in (dict(score=float('nan')), dict(passed=1), dict(family='other')):
            with self.assertRaises(ValueError):
                q.compare([rows[0], rows[1] | change], 'a', 'b')
        with self.assertRaises(ValueError):
            q.compare(rows * 2, 'a', 'b')

    def test_confirm(self):
        names = list('abcdefghijkl')
        plan = [(t, t, i) for t in names for i in range(2)]
        rows = [r for t, _, i in plan for r in pair(t, i)]
        def grade(test='quality', transfer=True):
            return q.confirm({'trial': (q.compare(rows, 'a', 'b', planned=plan), test)},
                             planned_tests=['trial'], transfer_verified=transfer,
                             power_adequate=True)['trial']['verdict']
        self.assertEqual(grade(), 'qualified')
        self.assertEqual(grade(transfer=False), 'inconclusive')
        for r in rows:
            r.update(score=1, passed=True)
        self.assertEqual(grade(), 'inconclusive')
        self.assertEqual(grade('seconds'), 'qualified')
        for r in rows[1::2]:
            r['seconds'] = 85
        self.assertEqual(grade('seconds'), 'inconclusive')
        rows[-1]['critical'] = True
        self.assertEqual(grade(), 'reject')
        rows.pop()
        self.assertEqual(grade(), 'inconclusive')

    def test_holm(self):
        self.assertEqual(q.holm([.04, .01, .02]), [.04, .03, .04])

    def test_unmatched_cost(self):
        rows = pair('x') + pair('y')[:1]
        r = q.compare(rows, 'a', 'b')
        self.assertEqual(r['arms']['a']['seconds'], 200)
        self.assertIsNone(r['savings'])

    def test_quality_boundary_and_binary_guard(self):
        plan = [(t, t, i) for t in 'abcdefghij' for i in range(2)]
        for gain, regression, expected in [(.35, False, 'qualified'),
                                           (.34999, False, 'inconclusive'),
                                           (.5, True, 'inconclusive')]:
            rows = [r for t, _, i in plan for r in pair(t, i, a=regression, b=False)]
            for r in rows:
                r['score'] = .30 if r['arm'] == 'a' else gain
            report = q.compare(rows, 'a', 'b', planned=plan)
            for metric in ('quality', 'seconds') if regression else ('quality',):
                with self.subTest(gain=gain, regression=regression, metric=metric):
                    result = q.confirm({'trial': (report, metric)}, planned_tests=['trial'],
                                       power_adequate=True, transfer_verified=True)
                    self.assertEqual(result['trial']['verdict'], expected)
