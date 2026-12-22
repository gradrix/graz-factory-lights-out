import json
from pathlib import Path
import tempfile
import unittest

from ops.skilllab import evidence, labplan, lifecycle
from ops.factory import modes

ARM = 'build-verify'
SOURCE = Path(labplan.__file__).parent / 'skills' / ARM


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.x = dict(name='local', model='q', local_lifecycle=True, arms=[ARM],
                      stage='search', n=10, k=3, requires_fingerprint=True)

    def inputs(self, split, better=True):
        names = [f'{split}-{i}' for i in range(10)]
        rows = []
        meta = []
        for label in ('none', ARM):
            meta.append(dict(model='q', arm=label, names=names, runtime='same', protocol=split,
                             revision=evidence.digest([evidence.tree(SOURCE)]) if label == ARM else 'base'))
            for task in names:
                success = (label == ARM) == better
                for i in range(3):
                    rows.append(dict(task=task, trial=f'{label}-{task}-{i}', arm=label, passed=success,
                                     score=int(success), reward_valid=True, skill_opened=label == ARM,
                                     skill_read_verified=label == ARM))
        return (*meta, rows)

    def test_planner_promotes_then_retires_only_the_measured_revision(self):
        config = dict(model='q', local_skill_registry=str(self.root/'local-skills'),
                      managed_role_skills={'qa': str(SOURCE)})
        for better in (True, False):
            x = dict(self.x, name=str(better))
            for split in ('search', 'heldout'):
                base, arm, rows = self.inputs(split, better)
                for meta in (base, arm):
                    path = labplan.cell_of(self.root, x, split, meta['arm'])
                    path.mkdir(parents=True)
                    (path/'inputs.json').write_text(json.dumps(meta))
                    (path/'harbor.log').write_text('cell done exit 0, 30 rows\n')
                    (path/'rows.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows if r['arm']==meta['arm']))
            self.assertEqual(labplan.next_action(self.root, x)['action'], 'done')
            self.assertEqual(x['lifecycle'][ARM], 'active' if better else 'retired')
            self.assertFalse(lifecycle.active(self.root/'local-skills', 'other', SOURCE))
            role = modes.role_config(config, {'models': {'q': {}}}, 'coder')
            self.assertEqual(role.get('review_skill_file'), str(SOURCE) if better else None)
            self.assertFalse((self.root/'promotions.jsonl').exists())

    def test_hold_on_invalid_or_uncertain_evidence(self):
        for fault in ('missing', 'unread', 'neutral', 'overlap', 'drift', 'opposite', 'duplicate', 'invalid'):
            with self.subTest(fault=fault):
                cells = {s:self.inputs(s, s == 'search' or fault != 'opposite') for s in ('search','heldout')}
                base, arm, rows = cells['heldout']
                if fault == 'invalid':
                    rows[-1].pop('reward_valid')
                if fault == 'missing':
                    rows.pop()
                if fault == 'duplicate':
                    rows[-1]['trial'] = rows[-2]['trial']
                if fault == 'unread':
                    rows[-1]['skill_read_verified'] = False
                if fault == 'neutral':
                    for r in rows:
                        r.update(passed=True, score=1)
                if fault == 'overlap':
                    cells['heldout'] = cells['search']
                if fault == 'drift':
                    arm['runtime'] = base['runtime'] = 'other'
                self.assertEqual(lifecycle.decide(self.root, self.x, ARM, cells), 'hold')
                self.assertFalse((self.root/'local-skills').exists())
