import json
import tempfile
import unittest
from pathlib import Path

from ops.factory.experience import classify, successful


class Experience(unittest.TestCase):
    def test_infrastructure_and_evaluator_failures_are_not_coder_prompt_lessons(self):
        self.assertEqual(classify({'error': 'WSL restarted; process vanished'})['learning_target'], 'controller')
        self.assertEqual(classify({'error': 'review_invalid malformed verdict'})['learning_target'], 'evaluator')
        self.assertEqual(classify({'error': 'Frozen environment manifest changed'})['learning_target'], 'coder')
        self.assertEqual(classify({'error': 'the feature failed'})['category'], 'unclassified')

    def test_only_observed_releases_become_relevant_successes_not_engine_claims(self):
        entries = [
            {'run': '/r/claim', 'repo': 'o/app', 'outcome': 'delivered', 'objective': 'API readiness'},
            {'run': '/r/old', 'repo': 'o/other', 'outcome': 'delivered', 'objective': 'CLI output'},
            {'event': 'release', 'run': '/r/old', 'repo': 'o/other', 'outcome': 'released', 'at': 1,
             'evidence': {'checks': 'CI, CLI behavior'}},
            {'run': '/r/good', 'repo': 'o/app', 'outcome': 'delivered', 'objective': 'API readiness', 'plan': ['fix API']},
            {'event': 'release', 'run': '/r/good', 'repo': 'o/app', 'outcome': 'released', 'at': 2,
             'evidence': {'checks': 'CI, HTTPS readiness and user operation'}},
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'ledger.jsonl'
            path.write_text(''.join(json.dumps(e) + '\n' for e in entries) + '{interrupted')
            result = successful(path, query='API readiness', repo='o/app')
            self.assertEqual([e['run'] for e in result], ['/r/good'])
            self.assertEqual(result[0]['plan'], ['fix API'])
            self.assertEqual(result[0]['scope'], 'recorded delivery checks only')
