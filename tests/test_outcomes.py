"""Public harness seams; real private fixture controls are separately calibrated."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'benchmark'))
import outcomes


class SealedOutcomes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        items = []
        for n in range(5):
            d = self.root / str(n)
            d.mkdir()
            item = {'id': str(n)}
            for k, text in [('request', 'make it work'), ('probe',
                'import json,sys\nfrom pathlib import Path\nprint(json.dumps({"passed":(Path(sys.argv[1])/"value").read_text()=="correct", "collateral":False}))\n')]:
                (d / k).write_text(text)
                item[k] = str(d / k)
            for k, text in [('base', 'old'), ('reference', 'correct'), ('wrong', 'wrong')]:
                (d / k).mkdir()
                (d / k / 'value').write_text(text)
                item[k] = str(d / k)
            items.append(item)
        self.spec = self.root / 'spec.json'
        self.spec.write_text(json.dumps({'items': items}))
        self.manifest = self.root / 'manifest.json'
        self.controls = self.root / 'controls.json'
        outcomes.freeze(self.spec, self.manifest)

    def test_controls_gate_export_and_hidden_paths_are_not_exported(self):
        outcomes.calibrate(self.manifest, self.controls)
        value = outcomes.export(self.manifest, self.controls, self.root / 'public.json')
        self.assertNotIn('probe', value['items'][0])
        self.assertNotIn('reference', value['items'][0])
        (self.root / '0/probe').write_text('print("wrong")')
        with self.assertRaisesRegex(ValueError, 'changed'):
            outcomes.load(self.manifest)

    def test_broken_reference_invalidates_calibration(self):
        (self.root / '0/reference/value').write_text('old')
        self.manifest.unlink()
        outcomes.freeze(self.spec, self.manifest)
        self.assertFalse(outcomes.calibrate(self.manifest, self.controls)['valid'])
        with self.assertRaisesRegex(ValueError, 'calibration'):
            outcomes.export(self.manifest, self.controls, self.root / 'public.json')

    def test_behavior_pass_without_delivery_is_not_useful_delivery(self):
        outcomes.calibrate(self.manifest, self.controls)
        candidate = self.root / '0/reference'
        receipt = self.root / 'receipt.json'
        receipt.write_text(json.dumps({'arm': 'local', 'candidate_sha256': outcomes.digest(candidate)}))
        row = outcomes.score(self.manifest, self.controls, '0', candidate, receipt, self.root / 'row.json')
        self.assertTrue(row['passed'])
        self.assertFalse(row['useful_delivery'])
        receipt.write_text(json.dumps({'arm': 'local', 'candidate_sha256': 'wrong'}))
        with self.assertRaisesRegex(ValueError, 'candidate'):
            outcomes.score(self.manifest, self.controls, '0', candidate, receipt, self.root / 'row.json')
