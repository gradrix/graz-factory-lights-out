import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops.skilllab import discovery


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        lab = tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.root = Path(lab.name)
        env = patch.dict(os.environ, SKILLS_FACTORY_LEDGER='')
        env.start()
        self.addCleanup(env.stop)

    def write(self, name, *rows):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(row)+'\n' for row in rows)+'{"broken":')

    def test_require_distinct_search_tasks_exclude_failures_and_hide_raw_data(self):
        a = dict(task='private-a', arm='none', dims={'output_format': 0, 'private message': 1})
        b = dict(a, task='private-b')
        source = 'runs/bench-search-none/rows.jsonl'
        self.write(source, a, a, dict(b, reward_valid=False), dict(b, exception='timeout'),
                   dict(b, arm='candidate'), dict(b, split='heldout'))
        self.write('runs/bench-heldout-none/rows.jsonl', b)
        self.assertEqual(discovery.discover(self.root), [])
        self.write(source, a, b, b, dict(a, task='private-c', dims={'output_format': 1}))
        proposals = discovery.discover(self.root)
        self.assertEqual(len(proposals), 1)
        p = proposals[0]
        self.assertIn('2 of 3', p['evidence'])
        self.assertNotIn('private', json.dumps(p))
        self.assertIn('name: '+p['name'], p['text'])
        self.assertEqual(p['cases'], discovery.generate(p['text']))

    def test_sanitized_ledger_and_factory_events(self):
        self.write('factory-events.jsonl', dict(run='private-1', category='retries'),
                   dict(run='private-2', category='retries'), dict(run='private-2', category='retries'))
        self.write('ledger', dict(run='private-A', error='dependency manifest changed'),
                   dict(run='private-B', error='edited pyproject.toml'),
                   dict(run='private-C', error='GPU lost'),
                   dict(run='private-D', error='GPU lost'))
        with patch.dict(os.environ, SKILLS_FACTORY_LEDGER=str(self.root/'ledger')):
            rows = discovery.discover(self.root)
        self.assertEqual({p['name'] for p in rows}, {'diagnose-retries', 'protect-manifests'})
        self.assertNotIn('private', json.dumps(rows))

    def test_compare_tools_only_on_same_task(self):
        rows = [dict(task=t, arm='none', score=1, dims={'quality': 1}, tool_calls=k)
                for t in ['a', 'b'] for k in [3, 25]]
        self.write('runs/bench-search-none/rows.jsonl', *rows)
        self.assertEqual(discovery.discover(self.root)[0]['name'], 'limit-tool-calls')

    def test_cases_and_variants(self):
        for text in ['Cite primary sources.', 'Produce valid JSON.', 'Always reply with "PONG".']:
            cases = discovery.generate(text)
            self.assertEqual({c['kind'] for c in cases}, {'positive','negative','adversarial','boundary'})
            self.assertEqual(len(cases), len({c['name'] for c in cases}))
            self.assertTrue(all(c['required'] and c['prompt'] for c in cases))
            self.assertEqual(len(set(discovery.variants(text)) - {text}), 2)
        self.assertIn('PONG', cases[0]['required'])

    def test_domain_specific_generation(self):
        for text, prefix in [('Write yes', 'literal'), ('Plan tasks with dependencies', 'order-tasks'),
                             ('Use red green TDD', 'test-first'), ('Review a change', 'verify-change')]:
            self.assertTrue(discovery.generate(text)[0]['name'].startswith(prefix))
        self.assertNotIn('secret', discovery.generate('Never include "secret" in output')[0]['required'])
        self.assertNotEqual(discovery.generate('Translate a poem'), discovery.generate('Choose a chart'))
