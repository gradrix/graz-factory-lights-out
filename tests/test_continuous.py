import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops.factory import continuous as c
from ops.skilllab.projection import continuous


class Continuous(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.identity = dict(image='fixed')
        self.controls = patch.object(c, 'Checks').start()
        self.addCleanup(patch.stopall)
        patch.object(c.gpu_turn, 'safe_point').start()

    def test_schedule(self):
        for i in range(40):
            spec = c.plan(i)
            self.assertEqual(spec['lane'], 'skills' if i%2 else 'factory')
            self.assertEqual(spec['arms'], c.plan(i+20)['arms'][::-1])
            self.assertEqual(spec['case'], c.plan(i+20)['case'])
        self.assertNotEqual(c.plan(1)['arms'], c.plan(61)['arms'])

    def test_restart_does_not_repeat_completed_arm(self):
        def run(spec, arm, checks):
            return dict(arm=arm, passed=arm=='base', seconds=1, tokens=10)
        with patch.object(c, 'trial', side_effect=[run({},'base',None), TimeoutError()]):
            c.tick(self.root,self.identity)
        self.assertIn(b'retry',continuous(self.root,'factory'))
        with self.assertRaises(ValueError):
            c.tick(self.root,dict(image='changed'))
        with patch.object(c, 'trial', side_effect=run) as trial:
            c.tick(self.root,self.identity)
            self.assertEqual(trial.call_count,1)
        page = continuous(self.root,'factory')
        self.assertIn(b'1/1',page)
        self.assertIn(b'0/1',page)
        self.assertNotIn(b'1/1',continuous(self.root,'skills'))
        c.write(self.root/'status.json',dict(at=0,phase='running',case='<script>'))
        self.assertIn(b'stale',continuous(self.root,'factory'))
        self.assertNotIn(b'<script>',continuous(self.root,'factory'))

    def test_invalid_is_separate_and_queue_advances(self):
        self.controls.side_effect=RuntimeError('private')
        for _ in range(3):
            c.tick(self.root,self.identity)
        receipt=json.loads((self.root/'receipts/000000000.json').read_text())
        self.assertEqual(receipt['state'],'invalid')
        self.assertNotIn('private',str(receipt))
        self.assertEqual(c.summary([receipt])['factory']['pairs'],0)
        self.assertIn(b'skills',continuous(self.root,'factory'))

    def test_hard_interrupts_cannot_pin_the_queue_forever(self):
        self.controls.side_effect=KeyboardInterrupt()
        for _ in range(3):
            with self.assertRaises(KeyboardInterrupt):
                c.tick(self.root,self.identity)
        c.tick(self.root,self.identity)
        receipt=json.loads((self.root/'receipts/000000000.json').read_text())
        self.assertEqual(receipt['errors'],['Interrupted']*3)
        self.assertEqual(receipt['state'],'invalid')
        self.assertEqual(self.controls.call_count,3)
