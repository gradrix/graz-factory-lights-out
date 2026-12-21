"""Skills-lab experiment planner (unit 31): search, forced retry when a positive skill went unopened, held-out
confirmation, judge, promotion; one action at a time."""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import labplan as plan  # noqa: E402


def run_cell(action, effects, opened=None):
    """Fake a finished cell for a `cell` action: scores per task with the arm's effect."""
    d = Path(action['out'])
    d.mkdir(parents=True)
    d.joinpath('cell.json').write_text('{}')
    arm = action['arm']
    rng = random.Random(arm + action['split'])
    rows = []
    for t in range(16):
        for _ in range(3):
            rows.append({'arm': arm, 'task': f't{t}', 'score': min(1, max(0, 0.3 + t / 40 + effects.get(arm, 0) + rng.gauss(0, 0.04))),
                         'skill_opened': arm != 'none', 'skill_read_verified': (opened or {}).get(arm, arm != 'none')})
    d.joinpath('rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    d.joinpath('harbor.log').write_text(f'harbor exit 0\ncell {arm} exit 0, {len(rows)} rows\n')


def drive(lab, effects, opened=None, judge=None, steps=40):
    actions = []
    for _ in range(steps):
        x = plan.current(lab)
        if x is None:
            break
        a = plan.next_action(lab, x)
        plan.save(lab, x)
        actions.append(a)
        if a['action'] == 'cell':
            run_cell(a, effects, opened)
        elif a['action'] == 'judge':
            if judge:
                judge(a)
            with open(a['rounds'], 'a') as f:
                f.write('round\n')
        elif a['action'] == 'promote':
            x['promotion'] = dict(x.get('promotion', {}), **{a['arm']: 'promoted'})
            plan.save(lab, x)
        elif a['action'] == 'done':
            break
    return actions


def experiment(arms):
    lab = Path(tempfile.mkdtemp())
    plan.save(lab, {'name': 'e1', 'arms': arms, 'n': 16, 'k': 3, 'stage': 'search'})
    return lab


class Stages(unittest.TestCase):
    def test_a_skill_that_helps_goes_through_heldout_judge_and_promotion(self):
        lab = experiment(['good', 'flat'])

        def judge(a):
            Path(a['out']).write_text(''.join(json.dumps({'arm': r['arm'], 'task': r['task'], 'judge': 0.5}) + '\n'
                                              for f in a['rows'] for r in plan.lab._read_rows([f])))
        actions = drive(lab, {'good': 0.2}, judge=judge)
        kinds = [(a['action'], a.get('split'), a.get('arm')) for a in actions]
        self.assertEqual(kinds[:3], [('cell', 'search', 'none'), ('cell', 'search', 'good'), ('cell', 'search', 'flat')])
        self.assertIn(('cell', 'heldout', 'good'), kinds)
        self.assertNotIn(('cell', 'heldout', 'flat'), kinds)
        self.assertIn(('judge', None, None), kinds)
        self.assertEqual(actions[-1]['action'], 'done')
        self.assertEqual(actions[-1]['promotion'], {'good': 'promoted'})

    def test_nothing_that_helps_ends_after_search(self):
        actions = drive(experiment(['flat', 'bad']), {'bad': -0.2})
        self.assertEqual(actions[-1], {'action': 'done', 'experiment': 'e1', 'winners': [], 'confirmed': [], 'promotion': {}})
        self.assertFalse(any(a.get('split') == 'heldout' for a in actions))

    def test_a_positive_but_unopened_skill_is_retried_forced(self):
        actions = drive(experiment(['shy']), {'shy': 0.03, 'shy+forced': 0.2}, opened={'shy': False})
        arms = [a.get('arm') for a in actions if a['action'] == 'cell']
        self.assertIn('shy+forced', arms)
        self.assertEqual(arms.count('shy+forced'), 2)  # search and held-out

    def test_asking_while_the_judge_waits_for_a_login_spends_no_round(self):
        lab = experiment(['good'])
        for _ in range(20):
            x = plan.current(lab)
            a = plan.next_action(lab, x)
            plan.save(lab, x)
            if a['action'] == 'cell':
                run_cell(a, {'good': 0.2})
            elif a['action'] == 'judge':
                break
        for _ in range(5):  # the runner asks again and again while no login is staged
            x = plan.current(lab)
            self.assertEqual(plan.next_action(lab, x)['action'], 'judge')
            plan.save(lab, x)

    def test_an_interrupted_cell_is_issued_again_to_resume(self):
        lab = experiment(['a'])
        x = plan.current(lab)
        first = plan.next_action(lab, x)
        Path(first['out']).mkdir(parents=True)
        Path(first['out'], 'cell.json').write_text('{}')
        again = plan.next_action(lab, x)  # the runner does one action at a time: unfinished means interrupted
        self.assertEqual((again['action'], again['out']), ('cell', first['out']))

    def test_the_judge_is_retried_at_most_three_times_then_promotion_decides(self):
        lab = experiment(['good'])
        actions = drive(lab, {'good': 0.2}, judge=lambda a: None)
        self.assertEqual(sum(a['action'] == 'judge' for a in actions), 3)
        self.assertEqual(actions[-1]['action'], 'done')


if __name__ == '__main__':
    unittest.main()


class Promote(unittest.TestCase):
    def test_promotion_runs_the_gates_and_records_the_outcome(self):
        import subprocess
        lab = experiment(['waydriver-lite'])

        def judge(a):
            Path(a['out']).write_text(''.join(
                json.dumps({'arm': r['arm'], 'task': r['task'], 'judge': 0.5 + (0.1 if r['arm'] != 'none' else 0), 'model': 'm'}) + '\n'
                for f in a['rows'] for r in plan.lab._read_rows([f])))
        for _ in range(40):
            x = plan.current(lab)
            a = plan.next_action(lab, x)
            plan.save(lab, x)
            if a['action'] == 'cell':
                run_cell(a, {'waydriver-lite': 0.2})
            elif a['action'] == 'judge':
                judge(a)
            elif a['action'] == 'promote':
                break
        repo = Path(tempfile.mkdtemp())
        for cmd in (['init', '-q', '-b', 'main'], ['config', 'user.email', 'lab@example.invalid'], ['config', 'user.name', 'lab'],
                    ['commit', '-q', '--allow-empty', '-m', 'start']):
            subprocess.run(['git', '-C', str(repo)] + cmd, check=True)
        x = plan.current(lab)
        outcome = plan.do_promote(lab, x, 'waydriver-lite', repo)
        self.assertTrue(outcome['waydriver-lite']['promoted'], outcome)
        self.assertTrue((repo / 'skills' / 'waydriver-lite' / 'EVIDENCE.md').exists())
        self.assertEqual(json.loads((lab / 'promotions.jsonl').read_text())['skill'], 'waydriver-lite')


class Lanes(unittest.TestCase):
    def test_a_build_experiment_runs_its_own_suite_in_its_own_lane(self):
        lab = Path(tempfile.mkdtemp())
        suite = lab / 'suites' / 'build-lite-v1'
        for task in ('snake', 'tetris'):
            (suite / task).mkdir(parents=True)
            (suite / task / 'task.toml').write_text(f'[task]\nname = "skilllab-build/{task}"\n')
        plan.save(lab, {'name': 'main1', 'arms': ['a'], 'n': 16, 'k': 3, 'stage': 'search'})
        x = plan.new(lab, 'build1', ['build-verify'], k=3, suite=str(suite), all_tasks=True, lane='build', priority=2)
        self.assertEqual((x['n'], x['suite'], x['lane'], x['priority']), (2, str(suite), 'build', 2))
        for split in ('search', 'heldout'):
            self.assertEqual((lab / 'lists' / f'build1-{split}.txt').read_text(), 'snake\ntetris\n')
        main, build = plan.next_overall(lab), plan.next_overall(lab, 'build')
        self.assertEqual(main['experiment'], 'main1')
        self.assertNotIn('suite', main)
        self.assertEqual((build['experiment'], build['suite']), ('build1', str(suite)))


class Finished(unittest.TestCase):
    def test_a_cell_with_a_task_not_done_is_not_finished(self):
        lab = Path(tempfile.mkdtemp())
        tasks = lab / 'tasks.txt'
        tasks.write_text('a\nb\n')
        d = lab / 'cell'
        (d / 'done').mkdir(parents=True)
        d.joinpath('cell.json').write_text(json.dumps({'tasks': str(tasks)}))
        d.joinpath('rows.jsonl').write_text('')
        d.joinpath('harbor.log').write_text('cell x exit 0, 6 rows\n')
        d.joinpath('done', 'a').write_text('')
        self.assertFalse(plan.finished(d))  # b's runs were void and its marker removed: it runs again
        d.joinpath('done', 'b').write_text('')
        self.assertTrue(plan.finished(d))


class DeclaredSplits(unittest.TestCase):
    def test_a_suite_that_declares_its_held_out_tasks_uses_them_instead_of_replication(self):
        lab_dir, suite = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for name, split in [('a', 'search'), ('b', 'search'), ('c', 'heldout'), ('d', None)]:
            (suite / name).mkdir()
            meta = f'split = "{split}"\n' if split else ''
            (suite / name / 'task.toml').write_text(f'[task]\nname = "s/{name}"\n\n[metadata]\narchetype = "build"\n{meta}')
        x = plan.new(lab_dir, 'b2', ['skill'], k=5, suite=suite, all_tasks=True)
        self.assertEqual((lab_dir / 'lists' / 'b2-search.txt').read_text().split(), ['a', 'b', 'd'])
        self.assertEqual((lab_dir / 'lists' / 'b2-heldout.txt').read_text().split(), ['c'])
        self.assertEqual(x['n'], 3)
        self.assertNotIn('heldout_is_replication', x)


class Model(unittest.TestCase):
    def test_an_experiment_with_its_own_model_passes_it_to_every_cell(self):
        lab_dir = Path(tempfile.mkdtemp())
        x = plan.new(lab_dir, 'm1', ['skill'], n=2, k=1, model='gemma4-26b')
        self.assertEqual(plan.next_action(lab_dir, x)['model'], 'gemma4-26b')
        y = plan.new(lab_dir, 'm2', ['skill'], n=2, k=1)
        self.assertNotIn('model', plan.next_action(lab_dir, y))


class ExploreOnBase(unittest.TestCase):
    def test_exploration_runs_on_the_base_experiments_suite_lane_and_model(self):
        import json
        from ops.skilllab import skillexplore
        lab_dir = Path(tempfile.mkdtemp())
        (lab_dir / 'experiments').mkdir()
        (lab_dir / 'experiments' / 'b2.json').write_text(json.dumps(
            {'name': 'b2', 'suite': '/s/build-lite-v2', 'lane': 'build', 'model': 'gemma4-26b'}))
        x = skillexplore.new(lab_dir, 'e1', 'build-verify', 'b2')
        self.assertEqual(x['lane'], 'build')
        self.assertEqual(skillexplore.carried(lab_dir, x), {'suite': '/s/build-lite-v2', 'model': 'gemma4-26b'})


class ScreenChain(unittest.TestCase):
    """A no-skill screen keeps the tasks the model does not always solve, screens more until it has enough, then
    queues the skill experiment and its from-scratch writer on them by itself."""

    def lab(self, pool, then=None, **kw):
        lab_dir = Path(tempfile.mkdtemp())
        (lab_dir / 'lists').mkdir()
        (lab_dir / 'pool.txt').write_text('\n'.join(pool) + '\n')
        (lab_dir / 'lists' / 'scr-search.txt').write_text('\n'.join(pool[:4]) + '\n')
        screen = dict({'pool': str(lab_dir / 'pool.txt'), 'batch': 4, 'search': 3, 'heldout': 2, 'min': 3,
                       'then': then or {'name': 'skills1', 'arms': ['sflo-open'], 'k': 2,
                                        'scratch': [{'name': 'scr-writer', 'skill': 'swe-fix'}]}}, **kw)
        plan.save(lab_dir, {'name': 'scr', 'arms': [], 'n': 4, 'k': 2, 'stage': 'search', 'lane': 'build',
                            'priority': 3, 'suite': '/s/swe', 'screen': screen})
        return lab_dir

    def finish(self, lab_dir, name, solved):
        x = json.loads((lab_dir / 'experiments' / f'{name}.json').read_text())
        a = plan.next_action(lab_dir, x)
        self.assertEqual(a['action'], 'cell')
        d = Path(a['out'])
        d.mkdir(parents=True)
        rows = []
        for t in Path(a['tasks']).read_text().split():
            for i in range(2):
                rows.append({'arm': 'none', 'task': 'swe/' + t, 'score': 1.0 if t in solved or i == 0 else 0.0})
        d.joinpath('rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        d.joinpath('harbor.log').write_text(f'cell none exit 0, {len(rows)} rows\n')
        a = plan.next_action(lab_dir, x)
        plan.save(lab_dir, x)
        return x, a

    def test_short_reserve_stops_without_a_judge_path(self):
        for size in (4,5):
            lab = self.lab([f"t{i}" for i in range(size)], reserve=2)
            x, _ = self.finish(lab, "scr", solved=set())
            self.assertEqual(x["screen_result"].get("stopped"),"insufficient unseen tasks")
            self.assertFalse((lab/"experiments/skills1.json").exists())

    def test_unfiltered_confirmation_never_enters_screening(self):
        lab = self.lab([f"t{i}" for i in range(15)], reserve=2)
        x, _ = self.finish(lab, "scr", solved={"t1","t2"})
        reserved = set(x["screen"]["reserved"])
        self.assertEqual(len(reserved),2)
        self.assertFalse(reserved.intersection((lab/"lists/scr-2-search.txt").read_text().split()))
        self.finish(lab, "scr-2", solved=set())
        self.assertEqual(set((lab/"lists/skills1-heldout.txt").read_text().split()),reserved)
        self.assertTrue(json.loads((lab/"experiments/skills1.json").read_text())["research_only"])

    def test_too_few_headroom_tasks_queue_the_next_batch_of_the_pool(self):
        pool = [f't{i}' for i in range(12)]
        lab_dir = self.lab(pool)
        x, a = self.finish(lab_dir, 'scr', solved={'t0', 't1', 't2'})
        self.assertEqual(a['action'], 'done')
        self.assertEqual(x['screen_result'], {'headroom': 1, 'screened': 4, 'next': 'scr-2'})
        y = json.loads((lab_dir / 'experiments' / 'scr-2.json').read_text())
        self.assertEqual(Path(y['lists']['search']).read_text().split(), ['t4', 't5', 't6', 't7'])
        self.assertEqual((y['lane'], y['priority'], y['suite'], y['screen']['chain']), ('build', 3, '/s/swe', ['scr']))

    def test_enough_headroom_queues_the_skill_experiment_and_the_scratch_writer(self):
        pool = [f't{i}' for i in range(12)]
        lab_dir = self.lab(pool)
        self.finish(lab_dir, 'scr', solved={'t0', 't1', 't2'})
        x, _ = self.finish(lab_dir, 'scr-2', solved=set())
        self.assertEqual(x['screen_result']['queued'], 'skills1')
        y = json.loads((lab_dir / 'experiments' / 'skills1.json').read_text())
        search = Path(y['lists']['search']).read_text().split()
        held = Path(y['lists']['heldout']).read_text().split()
        self.assertEqual(sorted(search + held), ['t3', 't4', 't5', 't6', 't7'])
        self.assertEqual((len(search), len(held), y['n'], y['k'], y['arms']), (3, 2, 3, 2, ['sflo-open']))
        self.assertEqual((y['suite'], y['lane']), ('/s/swe', 'build'))
        a = plan.next_action(lab_dir, y)
        self.assertEqual(Path(a['tasks']).read_text().split(), search)
        w = json.loads((lab_dir / 'experiments' / 'scr-writer.json').read_text())
        self.assertEqual((w['base'], w['scratch'], w['kind'], w['lane']), ('skills1', 'swe-fix', 'explore', 'build'))

    def test_a_used_up_pool_with_too_few_tasks_stops_without_an_experiment(self):
        lab_dir = self.lab([f't{i}' for i in range(4)])
        x, _ = self.finish(lab_dir, 'scr', solved={'t0', 't1', 't2'})
        self.assertEqual(x['screen_result']['stopped'], 'too few headroom tasks')
        self.assertFalse((lab_dir / 'experiments' / 'skills1.json').exists())

    def test_void_runs_are_not_headroom(self):
        rows = [{'task': 'a', 'score': None}, {'task': 'b', 'score': 0.0, 'reward_valid': False},
                {'task': 'c', 'score': 0.5}, {'task': 'd', 'score': 1.0}]
        self.assertEqual(plan.headroom(rows), ['c'])


class SnapshotTests(unittest.TestCase):
    def test_followup_uses_control_snapshot_and_resume_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp)
            plan.save(lab, dict(name='pilot', arms=['skill'], n=1, k=2, stage='search'))
            baseline = Path(plan.next_overall(lab)['out'])
            baseline.mkdir(parents=True)
            (baseline/'cell.json').write_text('{"code":"code-abcdef1"}')
            self.assertEqual(plan.next_overall(lab)['snapshot'], 'code-abcdef1')
            (baseline/'rows.jsonl').touch()
            (baseline/'harbor.log').write_text('cell none exit 0, 2 rows\n')
            action = plan.next_overall(lab)
            self.assertEqual((action['arm'], action['snapshot']), ('skill', 'code-abcdef1'))
            arm = Path(action['out'])
            arm.mkdir()
            (arm/'cell.json').write_text('{"code":"code-9999999"}')
            self.assertEqual(plan.next_overall(lab)['action'], 'idle')
