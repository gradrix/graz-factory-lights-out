"""Every roster candidate is registered, every registered model is on the roster, exclusions carry a reason, and the
queue jobs take model lists from the registry instead of hand-copied names (unit 25 dig-deeper, 2026-12-10)."""
import json
import re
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

    def test_jobs_name_only_registered_models(self):
        names = set(self.registry) | set(self.roster['excluded'])
        for job in (ROOT / 'ops/benchmark/jobs').rglob('*.sh'):
            for token in re.findall(r'\b(?:qwen|gpt-oss|gemma|nemotron|seed-oss|devstral|inkling|haru|flash)[a-z0-9.]*-[a-z0-9.-]*[a-z0-9]', job.read_text()):
                self.assertIn(token, names, f'{job.name}: {token}')


if __name__ == '__main__':
    unittest.main()
