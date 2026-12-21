"""Skills lab view (unit 31): experiments grouped by task list, each arm's verdict against none, nothing unescaped."""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import view  # noqa: E402


def cell(lab, name, arm, effect, tasks_file='/lab/lists/search24.txt', done=True):
    d = lab / 'runs' / name
    d.mkdir(parents=True)
    d.joinpath('cell.json').write_text(json.dumps({'arm': arm, 'tasks': tasks_file, 'k': 3, 'model': 'qwen4-35b',
                                                   'code': 'code-abc', 'started': '2026-12-14T01:00:00+02:00'}))
    rng = random.Random(arm)
    rows = []
    for t in range(12):
        for _ in range(3):
            rows.append({'arm': arm, 'task': f't{t}', 'score': min(1, max(0, 0.4 + t / 40 + effect + rng.gauss(0, 0.05))),
                         'passed': False, 'turns': 20, 'tool_calls': 30, 'tokens_in': 1000, 'tokens_out': 100,
                         'agent_s': 300, 'skill_opened': arm != 'none'})
    d.joinpath('rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    d.joinpath('harbor.log').write_text(f'harbor exit 0\ncell {arm} exit 0, {len(rows)} rows\n' if done else 'running\n')


class View(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        (self.lab / 'runs').mkdir()
        patches = [mock.patch.object(view, 'LAB', self.lab), mock.patch.object(view, 'LEASE', self.lab / 'lease')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_an_experiment_shows_each_arm_with_its_verdict_and_the_noise_floor(self):
        cell(self.lab, 'search24-none', 'none', 0)
        cell(self.lab, 'search24-way', 'waydriver-lite', 0.2)
        cell(self.lab, 'search24-<b>', '<b>bold</b>', 0, done=False)
        d = view.data()
        self.assertEqual(len(d['experiments']), 1)
        arms = {a['arm']: a['verdict'] for a in d['experiments'][0]['arms']}
        self.assertEqual(arms['waydriver-lite'], 'helps')
        page = view.page(d)
        self.assertIn('Verified entry reads', page)
        self.assertIn('class="good">helps', page)
        self.assertIn('no-skill noise ±', page)
        self.assertNotIn('<b>bold</b>', page)
        self.assertIn('&lt;b&gt;bold&lt;/b&gt;', page)
        self.assertEqual(sum(c['done'] for c in d['cells']), 2)

    def test_an_empty_lab_renders(self):
        page = view.page(view.data())
        self.assertIn('Skills lab', page)
        self.assertIn('None yet', page)


if __name__ == '__main__':
    unittest.main()


class Exploration(unittest.TestCase):
    def test_parts_show_what_they_do_queued_parts_and_rewrites(self):
        e = lambda diff, p: {'diff': diff, 'low90': diff - 0.05, 'high90': diff + 0.05, 'p_above_0': p, 'noise': 0.03,
                             'cost_share': {'turns': 0.1, 'tokens_in': -0.2}}
        x = {'name': 'ex', 'kind': 'explore', 'skill': 'waydriver-lite', 'base': 'search24', 'k': 3,
             'stage': 'rewrite1', 'screen': ['t'] * 12, 'parent': 'waydriver-lite~p',
             'units': {'i1': 'Read <everything>.', 'i2': 'Check each step.', 's2.1': 'Check.', 'i3': 'Stop.'},
             'pending': ['waydriver-lite~-s2.1'],
             'variants': {'waydriver-lite~p': '1. Read.'},
             'results': {'units': {'i1': e(-0.2, 0.0), 'i2': e(0.15, 0.95), 'i3': e(0.01, 0.6)},
                         'pruned': dict(e(0.15, 0.9), removed=['i2']),
                         'rewrites': [{'generation': 1, 'parent': 'waydriver-lite~p', 'note': 'no usable proposal in 6 attempts'}]}}
        page = view.exploration(x)
        self.assertIn('Exploring waydriver-lite', page)
        self.assertIn('Read &lt;everything&gt;.', page)
        self.assertIn('class="good nw">carries weight', page)     # removing i1 lowered the score by 0.2
        self.assertIn('class="bad nw">better without it', page)   # removing i2 raised it beyond noise
        self.assertIn('class="flat nw">no clear effect', page)
        self.assertIn('>queued<', page)                          # s2.1 is still running
        self.assertIn('+0.200', page)                            # i1's effect shown as with − without
        self.assertIn('no usable proposal in 6 attempts', page)
        self.assertIn('Best text so far (p)', page)


class Health(unittest.TestCase):
    def test_a_cell_counts_its_unscored_runs_by_cause_and_its_thrown_away_attempts(self):
        d = Path(tempfile.mkdtemp())
        (d / 'void').mkdir()
        (d / 'void' / 'task_a').write_text('2026-12-14T10:00\n2026-12-14T10:05\n')
        rows = ([{'score': 1.0, 'exception': None}] * 6 + [{'score': None, 'exception': 'no model answer'}]
                + [{'score': None, 'exception': 'AgentTimeoutError'}] + [{'score': None, 'exception': None}]
                + [{'score': 0.5, 'exception': 'AgentTimeoutError'}])
        h = view.health(rows, d)
        self.assertEqual((h['runs'], h['scored'], h['void'], h['timeout'], h['no_reward'], h['other'], h['void_attempts']),
                         (10, 7, 1, 2, 1, 0, 2))
        self.assertTrue(h['bad'])
        self.assertFalse(view.health([{'score': 1.0}] * 10, d)['bad'])


class ServedAsAScript(unittest.TestCase):
    def test_every_name_the_page_uses_is_defined_before_the_server_starts(self):
        # view.py runs as a script; a helper defined after `main()` is missing while it serves (2026-12-14 outage)
        source = (ROOT / 'ops' / 'skilllab' / 'view.py').read_text()
        tail = source[source.index("\nif __name__ == '__main__':"):]
        self.assertNotIn('\ndef ', tail)
        self.assertNotIn('\nclass ', tail)
