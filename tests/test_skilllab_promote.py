"""Promotion of a measured skill (unit 31): every gate must pass, private details never reach the public repository."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import promote  # noqa: E402


def result(verdict='helps', opened=0.8, arm='way', diff=0.12):
    metric = {'tasks': 12, 'arm_mean': 0.6, 'base_mean': 0.48, 'diff': diff, 'low90': 0.04, 'high90': 0.2,
              'p_above_0': 0.98, 'tasks_changed': {'better': 8, 'worse': 2, 'same': 2}}
    return {'arm': arm, 'base': 'none', 'verdict': verdict, 'skill_opened_share': 1,
            'skill_read_verified_share': opened, 'skill_read_unknown': 0,
            'skill_read_verified': int(60 * opened), 'skill_read_total': 60,
            'noise': {'tasks': 12, 'halfwidth': 0.03, 'tasks_that_vary': 0.5},
            'metrics': {k: dict(metric) for k in ('score', 'passed', 'turns', 'tool_calls', 'tokens_in', 'tokens_out', 'agent_s')}}


JUDGE = {'diff': 0.05, 'low90': -0.01, 'high90': 0.1, 'model': 'codex'}


def skill(text='Check each deliverable before you stop.'):
    d = Path(tempfile.mkdtemp()) / 'waydriver-lite'
    d.mkdir()
    d.joinpath('SKILL.md').write_text(f'---\nname: waydriver-lite\ndescription: "x"\n---\n\n{text}\n')
    return d


def repo():
    r = Path(tempfile.mkdtemp())
    for cmd in (['init', '-q', '-b', 'main'], ['config', 'user.email', 'lab@example.invalid'], ['config', 'user.name', 'lab'],
                ['commit', '-q', '--allow-empty', '-m', 'start']):
        subprocess.run(['git', '-C', str(r)] + cmd, check=True)
    return r


class Gates(unittest.TestCase):
    def test_proxy_or_incomplete_coverage_cannot_clear_gate(self):
        legacy = {k: v for k, v in result().items() if not k.startswith('skill_read_')}
        for heldout in (legacy, dict(result(), skill_read_unknown=1), dict(result(), skill_read_verified=0)):
            self.assertFalse(promote.gates(result(), heldout, JUDGE)[0])

    def test_a_skill_that_helps_on_both_splits_with_the_judge_not_worse_is_promoted_with_its_evidence(self):
        r = repo()
        ok, notes = promote.promote(skill(), result(), result(), JUDGE, r, code='abc123')
        self.assertTrue(ok, notes)
        evidence = (r / 'skills' / 'waydriver-lite' / 'EVIDENCE.md').read_text()
        self.assertIn('Held-out split', evidence)
        self.assertIn('+0.12 (+0.04 to +0.2)', evidence)
        log = subprocess.run(['git', '-C', str(r), 'log', '--oneline'], capture_output=True, text=True).stdout
        self.assertIn('waydriver-lite: held-out score +0.12', log)

    def test_each_failed_gate_blocks_and_is_named(self):
        cases = {
            'search verdict': (result('no evidence'), result(), JUDGE),
            'held-out verdict': (result(), result('hurts'), JUDGE),
            'verified': (result(), result(opened=0.2), JUDGE),
            'judge rates the arm worse': (result(), result(), dict(JUDGE, high90=-0.02)),
            'no judge': (result(), result(), None),
            'different arms': (result(arm='a'), result(arm='b'), JUDGE),
        }
        for label, (s, h, j) in cases.items():
            r = repo()
            ok, reasons = promote.promote(skill(), s, h, j, r)
            self.assertFalse(ok, label)
            self.assertTrue(any(label.split()[0] in reason for reason in reasons), (label, reasons))
            self.assertFalse((r / 'skills').exists(), label)

    def test_private_details_block_promotion(self):
        leaks = ['Ask node-1.lan first.', 'Use 100.64.0.8 for the model.', 'Mail grazju@example.com.',
                 'Token ghp_abcdefghijklmnopqrstuvwxyz0123.', 'Open https://git.ts.vpn.example.', 'Read the Dendrite notes.']
        for text in leaks:
            ok, reasons = promote.promote(skill(text), result(), result(), JUDGE, repo(), terms=['dendrite'])
            self.assertFalse(ok, text)
            self.assertTrue(any(r.startswith('privacy') for r in reasons), (text, reasons))

    def test_plain_text_passes_the_privacy_check(self):
        self.assertEqual(promote.privacy_findings(skill('Run the tests, then compare outputs to 1.5 and 2.0.'), ['dendrite']), [])


if __name__ == '__main__':
    unittest.main()
