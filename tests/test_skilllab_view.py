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
