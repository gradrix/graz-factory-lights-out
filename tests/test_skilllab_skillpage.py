"""Per-skill page of the skills lab view: text, dependencies, results against no skill and the other arms."""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import skillpage  # noqa: E402
import view  # noqa: E402


def cell(lab, name, arm, effect, task_prefix='skilllab-build/'):
    d = lab / 'runs' / name
    d.mkdir(parents=True)
    d.joinpath('cell.json').write_text(json.dumps({'arm': arm, 'tasks': '/lab/lists/build1-search.txt', 'k': 3,
                                                   'model': 'qwen4-35b', 'started': '2026-12-14T10:00:00+02:00'}))
    rng = random.Random(arm)
    rows = [{'arm': arm, 'task': f'{task_prefix}t{t}', 'trial': f't{t}__{arm}{i}',
             'score': min(1, max(0, 0.5 + effect + rng.gauss(0, 0.03))), 'dims': {'api': 1.0, 'page': 0.5},
             'turns': 20, 'tool_calls': 30, 'tokens_in': 1000, 'tokens_out': 100, 'agent_s': 300, 'skill_opened': arm != 'none'}
            for t in range(6) for i in range(3)]
    d.joinpath('rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    d.joinpath('harbor.log').write_text(f'cell {arm} exit 0, {len(rows)} rows\n')


class SkillPage(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        (self.lab / 'runs').mkdir()
        p = mock.patch.object(view, 'LAB', self.lab)
        p.start()
        self.addCleanup(p.stop)
        cell(self.lab, 'build1-search-none', 'none', 0)
        cell(self.lab, 'build1-search-build-verify', 'build-verify', 0.2)
        cell(self.lab, 'build1-search-browser-game', 'browser-game', -0.1)

    def test_a_skill_page_shows_its_text_and_its_results_against_the_base_and_the_other_arms(self):
        page = skillpage.page('build-verify', view.cells(self.lab), self.lab, view.CSS, 'https://play.example/')
        self.assertIn('Verified entry reads', page)
        self.assertIn('name: build-verify', page)                    # the text
        self.assertIn('none (base model)', page)                     # the base row
        self.assertIn('href="/skill/browser-game"', page)            # the other arm on the same tasks
        self.assertIn('style="font-weight:600"><td><a href="/skill/build-verify"', page)
        self.assertIn('helps', page)
        self.assertIn('Task by task', page)
        self.assertIn('href="https://play.example/build1-search-build-verify/t0__build-verify0/"', page)  # built app
        self.assertIn('page 0.50', page)                              # checks below 1

    def test_a_stack_lists_the_skills_it_hands_work_to(self):
        page = skillpage.page('sflo-new', view.cells(self.lab), self.lab, view.CSS, '/')
        self.assertIn('5 skills offered together', page)
        self.assertIn('Hands work to: ', page)
        self.assertIn('<span>s-dev</span>', page)
        self.assertIn('No runs of this arm yet', page)

    def test_the_home_page_lists_the_skills_and_links_them(self):
        d = view.data()
        names = {s['arm']: s for s in d['skills']}
        self.assertEqual(names['build-verify']['runs'], 18)
        self.assertGreater(names['sflo-open']['words'], 1000)
        self.assertIn('href="/skill/build-verify"', view.page(d))

    def test_an_unknown_arm_renders_without_text(self):
        page = skillpage.page('<script>', [], self.lab, view.CSS, '/')
        self.assertNotIn('<script>', page.split('</style>', 1)[1])


if __name__ == '__main__':
    unittest.main()
