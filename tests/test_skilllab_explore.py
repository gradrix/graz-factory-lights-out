"""Skill exploration (unit 31): a skill splits into items and sentences, removal variants are screened on the most
informative tasks against the base experiment's own runs, units whose removal helps are pruned, qwen4 rewrites are
screened generation by generation, and the best text goes to a normal confirmation experiment."""
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import skillexplore as explore  # noqa: E402
import labplan  # noqa: E402

SKILL = """---
name: demo
description: "Do the demo thing. Use for demos."
---

# Demo

1. **First.** Read everything. List the goals.
2. **Second.** Check each step right away. Never guess values.
3. **Third.** Stop when done.
"""


class Text(unittest.TestCase):
    def test_units_are_items_and_the_sentences_of_items_with_several(self):
        self.assertEqual([u for u, _ in explore.units(SKILL)], ['i1', 's1.1', 's1.2', 'i2', 's2.1', 's2.2', 'i3'])
        self.assertEqual(dict(explore.units(SKILL))['s2.2'], 'Never guess values.')

    def test_removing_an_item_renumbers_and_keeps_frontmatter_and_heading(self):
        out = explore.without(SKILL, 'i2')
        self.assertTrue(out.startswith(SKILL[:SKILL.index('# Demo')]))
        self.assertIn('# Demo', out)
        self.assertIn('2. **Third.** Stop when done.', out)
        self.assertNotIn('Second', out)

    def test_removing_sentences_keeps_the_label_and_the_rest(self):
        out = explore.without(SKILL, 's1.1+s2.2')
        self.assertIn('1. **First.** List the goals.', out)
        self.assertIn('2. **Second.** Check each step right away.', out)
        self.assertNotIn('guess', out)

    def test_a_skill_without_a_list_splits_into_paragraphs(self):
        text = '# T\n\nOne thing. Two things.\n\nThird thing here.\n'
        self.assertEqual([u for u, _ in explore.units(text)], ['i1', 's1.1', 's1.2', 'i2'])
        self.assertEqual(explore.without(text, 'i1').strip(), '# T\n\nThird thing here.')

    def test_proposals_with_frontmatter_or_too_long_are_refused(self):
        self.assertIsNone(explore.clean('---\nname: x\n---\n' + 'word ' * 30, 100))
        self.assertIsNone(explore.clean('word ' * 120, 100))
        self.assertEqual(explore.clean('<think>hm</think>\n```markdown\n' + 'word ' * 30 + '\n```', 100),
                         ('word ' * 30).strip())


class Screen(unittest.TestCase):
    def test_varied_and_middling_tasks_first_always_solved_last(self):
        rows = [{'arm': 'none', 'task': t, 'score': s} for t, s in
                [('solved', 1), ('solved', 1), ('flaky', 0), ('flaky', 1), ('half', 0.5), ('half', 0.5),
                 ('unsolved', 0), ('unsolved', 0)]]
        self.assertEqual(explore.screen_tasks(rows, {'none'}, 3), ['flaky', 'half', 'unsolved'])


# fake lab: per-arm score shifts on every task, a little noise
SHIFT = {'none': -0.1, 'demo': 0.0, 'demo~-i1': 0.0, 'demo~-i2': -0.25, 'demo~-i3': 0.0,
         'demo~-s2.1': -0.25, 'demo~-s2.2': 0.2, 'demo~p': 0.2, 'demo~r1.1': 0.4, 'demo~r1.2': 0.2,
         'demo~r2.1': 0.4, 'demo~r2.2': 0.35}


def fake_cell(path, arm, tasks, k=3):
    d = Path(path)
    d.mkdir(parents=True, exist_ok=True)
    rng = random.Random(arm)
    rows = [{'arm': arm, 'task': f'skill2env/{t}', 'trial': f'{t}__{arm}{i}',
             'score': min(1.0, max(0.0, 0.3 + 0.02 * int(t.split('_')[1]) + SHIFT.get(arm, 0) + rng.gauss(0, 0.02))),
             'turns': 10, 'tokens_in': 1000, 'agent_s': 60, 'skill_opened': arm != 'none', 'dims': {'a': 0}}
            for n, t in enumerate(tasks) for i in range(k)]
    (d / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    (d / 'cell.json').write_text('{}')
    (d / 'harbor.log').write_text(f'cell {arm} exit 0, {len(rows)} rows\n')


class Flow(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        skill = self.lab / 'src' / 'demo'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text(SKILL)
        patcher = mock.patch.object(explore, 'skill_dir', lambda arm: skill)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tasks = [f'task_{n}' for n in range(16)]
        (self.lab / 'lists').mkdir()
        for split in ('search', 'heldout'):
            (self.lab / 'lists' / f'base-{split}.txt').write_text('\n'.join(self.tasks) + '\n')
        labplan.save(self.lab, {'name': 'base', 'arms': ['demo', 'other'], 'n': 16, 'k': 3, 'stage': 'search',
                                'created': 1})
        explore.new(self.lab, 'ex', 'demo', 'base', n=8, generations=2, proposals=2)
        self.proposals = iter([['word ' * 22 + 'a', 'word ' * 22 + 'b'], ['word ' * 22 + 'c', 'word ' * 22 + 'd']])

    def step(self):
        a = labplan.next_overall(self.lab)
        if a['action'] == 'cell':
            tasks = [t.strip() for t in Path(a['tasks']).read_text().split() if t.strip()]
            fake_cell(a['out'], a['arm'], tasks)
        elif a['action'] == 'propose':
            x = json.loads((self.lab / 'experiments' / 'ex.json').read_text())
            answers = iter(next(self.proposals, []))
            explore.propose(self.lab, x, lambda prompt: next(answers, ''))
            labplan.save(self.lab, x)
        return a

    def test_the_exploration_waits_for_its_baseline_and_lets_the_base_experiment_run(self):
        first = self.step()
        self.assertEqual((first['experiment'], first['arm']), ('base', 'none'))
        second = self.step()
        self.assertEqual((second['experiment'], second['arm']), ('base', 'demo'))
        third = self.step()  # baselines there: the exploration (priority 1) goes first
        self.assertEqual((third['experiment'], third['split'], third['arm']), ('ex', 'screen', 'demo~-i1'))
        screen = (self.lab / 'lists' / 'ex-screen.txt').read_text().split()
        self.assertEqual(len(screen), 8)
        variant = Path(third['skills']) / 'demo' / 'SKILL.md'
        self.assertEqual(variant.read_text(), explore.without(SKILL, 'i1'))

    def test_whole_flow_to_a_confirmation_experiment(self):
        actions = [self.step() for _ in range(40)]
        cells = [(a['experiment'], a.get('split'), a.get('arm')) for a in actions if a['action'] == 'cell']
        ex_arms = [arm for e, _, arm in cells if e == 'ex']
        # items, then sentences only for the item whose removal moved the score, then the prune, then rewrites
        self.assertEqual(ex_arms[:3], ['demo~-i1', 'demo~-i2', 'demo~-i3'])
        self.assertEqual(ex_arms[3:5], ['demo~-s2.1', 'demo~-s2.2'])
        self.assertNotIn('demo~-s1.1', ex_arms)
        self.assertEqual(ex_arms[5], 'demo~p')
        self.assertEqual(ex_arms[6:], ['demo~r1.1', 'demo~r1.2', 'demo~r2.1', 'demo~r2.2'])
        x = json.loads((self.lab / 'experiments' / 'ex.json').read_text())
        units = x['results']['units']
        self.assertLess(units['i2']['diff'], 0)  # the variant without item 2 scored lower: item 2 helps
        self.assertGreater(units['s2.2']['diff'], 0)
        self.assertEqual(x['removed'], ['s2.2'])
        self.assertEqual(x['parent'], 'demo~r1.1')  # generation 2 did not beat it
        self.assertEqual(x['stage'], 'confirm')
        confirm = json.loads((self.lab / 'experiments' / 'ex-confirm.json').read_text())
        self.assertEqual(confirm['arms'], ['demo~r1.1'])
        confirm_cells = [(s, arm) for e, s, arm in cells if e == 'ex-confirm']
        self.assertNotIn(('search', 'none'), confirm_cells)  # reused from the base experiment
        self.assertIn(('search', 'demo~r1.1'), confirm_cells)
        first = next(a for a in actions if a.get('experiment') == 'ex-confirm' and a['action'] == 'cell')
        self.assertTrue(first['skills'].endswith('variants/demo~r1.1'))
        self.assertTrue(first['tasks'].endswith('base-search.txt'))

    def test_no_usable_proposal_ends_with_the_current_best(self):
        self.proposals = iter([['---\nfront: matter\n---\nbad', 'x'], []])
        for _ in range(30):
            a = self.step()
            if a['action'] == 'idle':
                break
        x = json.loads((self.lab / 'experiments' / 'ex.json').read_text())
        self.assertEqual(x['results']['rewrites'][-1]['note'], 'no usable proposal in 4 attempts')
        self.assertEqual(x['parent'], 'demo~p')
        self.assertEqual(x['stage'], 'confirm')


class Cells(unittest.TestCase):
    def test_only_a_clean_end_finishes_a_cell(self):
        d = Path(tempfile.mkdtemp())
        (d / 'rows.jsonl').write_text('')
        (d / 'harbor.log').write_text('stopped: cell a at task_1 (exit 75); the next run resumes\n')
        self.assertFalse(labplan.finished(d))
        (d / 'harbor.log').write_text('cell a exit 0, 9 rows\n')
        self.assertTrue(labplan.finished(d))

    def test_the_night_window_picks_the_factory_class(self):
        fn = f"source <(sed -n '/^lease_class()/,/^}}/p' {ROOT}/ops/skilllab/cell.sh); lease_class"
        run = lambda env: subprocess.run(['bash', '-c', fn], capture_output=True, text=True,
                                         env={'PATH': '/usr/bin:/bin', **env}).stdout.strip()
        self.assertEqual(run({'SKILLS_NIGHT': '00-24'}), 'factory')
        self.assertEqual(run({'SKILLS_NIGHT': '00-00'}), 'batch')
        self.assertEqual(run({'SKILLS_CLASS': 'interactive', 'SKILLS_NIGHT': '00-24'}), 'interactive')


if __name__ == '__main__':
    unittest.main()


class Scratch(unittest.TestCase):
    """A skill written from nothing: qwen4 reads the failures of `none`, writes description and body; the winner is
    improved and confirmed like any explored skill."""

    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        tasks = [f'task_{n}' for n in range(16)]
        (self.lab / 'lists').mkdir()
        for split in ('search', 'heldout'):
            (self.lab / 'lists' / f'base-{split}.txt').write_text('\n'.join(tasks) + '\n')
        labplan.save(self.lab, {'name': 'base', 'arms': ['other'], 'n': 16, 'k': 3, 'stage': 'search', 'created': 1,
                                'suite': '/suites/build', 'lane': 'build'})
        explore.new(self.lab, 'sc', None, 'base', n=8, generations=2, proposals=2, scratch='work-check')
        body = '1. ' + 'word ' * 25
        self.answers = iter([f'description: Use when building or fixing any app or tool from a written request.\n\n{body}a',
                             'no description line here\n' + body, f'description: Use for every build task given to you.\n\n{body}b',
                             body + 'c', body + 'd'])
        self.shift = {'none': -0.1, 'work-check~r1.1': 0.3, 'work-check~r1.2': 0.0, 'work-check~r2.1': 0.3,
                      'work-check~r2.2': 0.1}

    def test_written_from_the_failures_of_none_then_confirmed(self):
        prompts = []
        with mock.patch.dict(SHIFT, self.shift):
            for _ in range(40):
                a = labplan.next_overall(self.lab, lane='build')
                if a['action'] == 'cell':
                    fake_cell(a['out'], a['arm'], Path(a['tasks']).read_text().split())
                elif a['action'] == 'propose':
                    x = json.loads((self.lab / 'experiments' / 'sc.json').read_text())
                    explore.propose(self.lab, x, lambda p: prompts.append(p) or next(self.answers, ''))
                    labplan.save(self.lab, x)
                elif a['action'] == 'idle':
                    break
        self.assertIn('working without any skill', prompts[0])
        self.assertNotIn('working without any skill', prompts[-1])  # generation 2 rewrites the winner
        text = (self.lab / 'variants' / 'work-check~r1.1' / 'work-check' / 'SKILL.md').read_text()
        self.assertTrue(text.startswith('---\nname: work-check\ndescription: Use when building or fixing'))
        self.assertTrue(text.rstrip().endswith('a'))
        x = json.loads((self.lab / 'experiments' / 'sc.json').read_text())
        self.assertEqual(x['parent'], 'work-check~r1.1')
        self.assertEqual(x['stage'], 'confirm')
        confirm = json.loads((self.lab / 'experiments' / 'sc-confirm.json').read_text())
        self.assertEqual((confirm['arms'], confirm['suite'], confirm['lane']), (['work-check~r1.1'], '/suites/build', 'build'))

    def test_a_scratch_name_is_a_plain_skill_name(self):
        with self.assertRaises(ValueError):
            explore.new(self.lab, 'bad', None, 'base', scratch='../x')
