"""Every roster candidate is registered, every registered model is on the roster, and exclusions carry a reason
(unit 25 dig-deeper, 2026-12-10; since 2026-12-15 only qwen4 in vLLM is registered)."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Roster(unittest.TestCase):
    def setUp(self):
        self.roster = json.loads((ROOT / 'ops/models/roster.json').read_text())
        self.registry = json.loads((ROOT / 'ops/models/registry.json').read_text())['models']

    def test_candidates_and_registry_agree(self):
        self.assertEqual(set(self.roster['candidates']), set(self.registry))

    def test_exclusions_are_not_registered_and_have_reasons(self):
        for name, reason in self.roster['excluded'].items():
            self.assertNotIn(name, self.registry)
            self.assertGreater(len(reason.strip()), 10, name)


if __name__ == '__main__':
    unittest.main()
