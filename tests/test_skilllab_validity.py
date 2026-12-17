import unittest
from ops.skilllab.validity import analyze, holm


def fixture(n=4):
    return [dict(task=str(t), family=str(t), repeat=r, arm=a, valid=True, passed=bool(a),
                 score=float(a), tokens=10, active=2, wall=3, queue=1, pause=0)
            for t in range(n) for r in range(2) for a in range(2)]


class Validity(unittest.TestCase):
    def test_denominators(self):
        rows=fixture()
        result=analyze(rows,rows)
        self.assertEqual((result.tasks,result.families,result.matched),(4,4,8))
        self.assertEqual(result.quality,(1,1,1))
        self.assertEqual(result.pass_delta,(1,1,1))
        self.assertEqual(result.wtl,(4,0,0))
        self.assertEqual(result.p_value,.125)
        self.assertIsNone(result.costs[0]['tokens_per_success'])
        self.assertEqual(result.costs[1]['tokens_per_success'],10)
        self.assertEqual(result.verdict,'inconclusive')

    def test_partial(self):
        rows=fixture()
        report=analyze(rows,rows[:-1])
        self.assertEqual(report.matched,7)
        self.assertEqual(report.missing,1)
        self.assertEqual(report.sensitivity,(.75,1))
        self.assertEqual(report.verdict,'inconclusive')
        self.assertIsNone(analyze(rows,[]).quality)

    def test_duplicates(self):
        rows=fixture()
        for data in [rows+rows[:1],[dict(rows[0],family='other')], [dict(rows[0],score=float('nan'))]]:
            with self.assertRaises(ValueError):
                analyze(rows,data)

    def test_tied_and_cost(self):
        rows=fixture()
        for r in rows:
            r.update(score=.5,passed=r['repeat']==1)
        rows[0]['tokens']=None
        result=analyze(rows,rows)
        self.assertEqual(result.quality,(0,0,0))
        self.assertEqual(result.p_value,1)
        self.assertEqual(result.costs[1]['tokens_per_success'],20)
        self.assertIsNone(result.costs[0]['tokens_per_success'])
        self.assertIsNone(result.saving)

    def test_family(self):
        rows=fixture()
        for row in rows:
            row['family']='same'
        result=analyze(rows,rows)
        self.assertEqual(result.families,1)
        self.assertEqual(result.p_value,1)
        self.assertEqual(holm([.03,.01,.9]),[.06,.03,.9])

    def test_invalid(self):
        rows=fixture()
        rows[1].update(valid=False,score=None,passed=None)
        result=analyze(rows,rows)
        self.assertEqual(result.excluded,1)
        self.assertEqual(result.matched,7)
        self.assertEqual(result.costs[1]['tokens'],80)
        self.assertIsNone(result.costs[1]['tokens_per_success'])

    def test_equal_task_weight_and_savings(self):
        rows=fixture(2)[:-2]
        for r in rows:
            r.update(passed=True,tokens=50 if r['arm'] else 100)
            if r['task']=='1':
                r['score']=0
        result=analyze(rows,rows)
        self.assertEqual(result.quality[0],.5)
        self.assertEqual(result.saving,(.5,.5,.5))
        self.assertEqual(result,analyze(rows,list(reversed(rows))))

    def test_bad_schedule(self):
        rows=fixture()
        for bad in [[],rows[:-1],rows+rows[:1]]:
            with self.assertRaises(ValueError):
                analyze(bad,[])
