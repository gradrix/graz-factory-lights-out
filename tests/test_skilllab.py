"""Skills lab (unit 31): fixed task lists with a held-out split, one row per Harbor trial, and paired verdicts that
need a gain beyond the base arm's own noise."""
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import lab  # noqa: E402


class RelayCleanup(unittest.TestCase):
    def test_cell_releases_relay_on_success_and_failure(self):
        subprocess.run(["bash", "tests/skilllab_cleanup.sh"], cwd=ROOT, check=True, timeout=20)


def suite(root, n=60):
    kinds = ['repair_debug', 'audit_report', 'plan_decide']
    for i in range(n):
        d = Path(root) / f'task_{i}'
        d.mkdir(parents=True)
        image = 'python' if i % 4 else 'node'
        d.joinpath('task.toml').write_text(
            f'[task]\nname = "s/task_{i}"\n[metadata]\narchetype = "{kinds[i % 3]}"\ncomplexity = "standard"\n'
            f'[metadata.base_image_pins]\n"{image}:3.12-slim" = "sha256:x"\n')
    return root


class Pick(unittest.TestCase):
    def test_lists_are_fixed_stratified_and_never_mix_the_splits(self):
        root = suite(tempfile.mkdtemp())
        tasks = lab.tasks_of(root)
        search = lab.pick(tasks, 12, 'search', images=['python'])
        heldout = lab.pick(tasks, 12, 'heldout', images=['python'])
        self.assertEqual([t['name'] for t in search], [t['name'] for t in lab.pick(tasks, 12, 'search', images=['python'])])
        self.assertFalse({t['name'] for t in search} & {t['name'] for t in heldout})
        self.assertEqual({t['image'] for t in search}, {'python'})
        self.assertTrue(all(t['dir'] == t['name'].split('/')[1] for t in search))
        counts = {k: sum(t['archetype'] == k for t in search) for k in ('repair_debug', 'audit_report', 'plan_decide')}
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)


def trial(job, name, rewards, steps, start='2026-12-14T00:00:00Z', end='2026-12-14T00:10:00Z', exception=None):
    d = Path(job) / name
    (d / 'agent').mkdir(parents=True)
    d.joinpath('result.json').write_text(json.dumps({
        'task_name': f's/{name.split("__")[0]}', 'trial_name': name,
        'verifier_result': {'rewards': rewards}, 'reward_valid': True, 'exception_info': exception,
        'agent_result': {'n_input_tokens': 1000, 'n_output_tokens': 100, 'n_cache_tokens': 800},
        'agent_execution': {'started_at': start, 'finished_at': end}}))
    d.joinpath('agent', 'trajectory.json').write_text(json.dumps({'steps': steps}))


class Rows(unittest.TestCase):
    def test_a_row_scores_the_reward_dimensions_counts_turns_and_calls_and_drops_gpu_waits(self):
        job = tempfile.mkdtemp()
        steps = [{'source': 'user'},
                 {'source': 'agent', 'tool_calls': [{'arguments': {'path': '/skills/x/SKILL.md'}}, {'arguments': {}}]},
                 {'source': 'agent', 'tool_calls': []}]
        trial(job, 'task_1__a', {'a': 1, 'b': 0.5}, steps)
        t0 = lab._time('2026-12-14T00:00:00Z')
        calls = [{'ts': t0 + 10, 'gpu_wait_s': 60}, {'ts': t0 + 100, 'gpu_wait_s': 0}, {'ts': t0 + 9999, 'gpu_wait_s': 500}]
        row = lab.rows(job, 'x', calls)[0]
        self.assertEqual((row['score'], row['passed'], row['turns'], row['tool_calls']), (0.75, False, 2, 2))
        self.assertEqual((row['agent_s'], row['model_calls'], row['skill_opened']), (540.0, 2, True))

    def test_a_trial_without_rewards_has_no_score(self):
        job = tempfile.mkdtemp()
        trial(job, 'task_2__a', {}, [], exception={'exception_type': 'AgentTimeoutError'})
        row = lab.rows(job, 'none')[0]
        self.assertEqual((row['score'], row['passed'], row['exception']), (None, None, 'AgentTimeoutError'))

    def test_a_run_that_never_got_a_model_answer_is_no_measurement(self):
        job = tempfile.mkdtemp()
        trial(job, 'task_3__a', {'a': 0.0}, [{'source': 'agent', 'tool_calls': []}])
        p = Path(job) / 'task_3__a' / 'result.json'
        r = json.loads(p.read_text())
        r['agent_result']['n_input_tokens'] = 0
        p.write_text(json.dumps(r))
        row = lab.rows(job, 'none')[0]
        self.assertEqual((row['score'], row['turns'], row['tokens_in'], row['exception']), (None, None, None, 'no model answer'))


def rows_for(arm, effect, tasks=30, k=4, seed=1, noise=0.1):
    rng = random.Random(seed)
    out = []
    for t in range(tasks):
        base = rng.random() * 0.6 + 0.2
        for _ in range(k):
            out.append({'arm': arm, 'task': f't{t}', 'score': min(1, max(0, base + effect + rng.gauss(0, noise))),
                        'turns': 20 - effect * 10, 'skill_opened': arm != 'none'})
    return out


class Compare(unittest.TestCase):
    def test_headroom_counts_the_tasks_no_skill_does_not_already_solve(self):
        rows = [{'arm': 'none', 'task': 't1', 'score': 1.0}, {'arm': 'none', 'task': 't1', 'score': 1.0},
                {'arm': 'none', 'task': 't2', 'score': 0.5}, {'arm': 's', 'task': 't1', 'score': 1.0, 'skill_opened': True}]
        self.assertEqual(lab.compare(rows, 's')['headroom'], {'tasks': 2, 'below_ceiling': 1})

    def test_the_resolution_shrinks_with_more_tasks_and_says_how_many_a_small_gain_needs(self):
        few = lab.compare(rows_for('none', 0, tasks=5) + rows_for('s', 0, tasks=5, seed=2), 's')['resolution']
        many = lab.compare(rows_for('none', 0, tasks=40) + rows_for('s', 0, tasks=40, seed=2), 's')['resolution']
        self.assertGreater(few['min_effect'], many['min_effect'])
        self.assertGreater(many['tasks_for_target'], 3)
        self.assertIsNone(lab.resolution(rows_for('none', 0, tasks=2), 's', 'none'))

    def test_a_clear_gain_beyond_noise_helps(self):
        verdict = lab.compare(rows_for('none', 0) + rows_for('s', 0.2), 's')
        self.assertEqual(verdict['verdict'], 'helps')
        self.assertGreater(verdict['metrics']['score']['tasks_changed']['better'], 20)

    def test_a_clear_loss_hurts(self):
        self.assertEqual(lab.compare(rows_for('none', 0) + rows_for('s', -0.2), 's')['verdict'], 'hurts')

    def test_the_same_arm_under_another_name_shows_no_evidence(self):
        same = [dict(r, arm='s') for r in rows_for('none', 0, seed=7)]
        self.assertEqual(lab.compare(rows_for('none', 0) + same, 's')['verdict'], 'no evidence')

    def test_a_gain_smaller_than_the_noise_floor_is_no_evidence(self):
        rows_ = rows_for('none', 0, noise=0.3, k=4, tasks=200) + rows_for('s', 0.02, noise=0.3, k=4, tasks=200)
        result = lab.compare(rows_, 's')
        self.assertLess(result['metrics']['score']['diff'], result['noise']['halfwidth'])
        self.assertEqual(result['verdict'], 'no evidence')

    def test_one_sample_per_task_gives_no_verdict(self):
        result = lab.compare(rows_for('none', 0, k=1) + rows_for('s', 0.3, k=1), 's')
        self.assertTrue(result['verdict'].startswith('no noise floor'))


if __name__ == '__main__':
    unittest.main()


class GpuQueueTimeouts(unittest.TestCase):
    def test_a_timeout_spent_waiting_for_the_gpu_is_no_measurement_and_a_real_one_stays(self):
        job = tempfile.mkdtemp()
        timeout = {'exception_type': 'AgentTimeoutError'}
        end = '2026-12-14T00:30:00Z'
        trial(job, 'task_1__queued', {'a': 0}, [], end=end, exception=timeout)
        trial(job, 'task_2__slow', {'a': 0}, [], end=end, exception=timeout)
        t0 = lab._time('2026-12-14T00:00:00Z')
        calls = [{'ts': t0 + 100, 'gpu_wait_s': 886}]  # only the first trial's window holds this call
        mine = [c for c in calls]
        queued = lab.row_of(Path(job) / 'task_1__queued', 'x', mine)
        self.assertEqual((queued['exception'], queued['score'], queued['reward_valid']),
                         (lab.GPU_WAIT_TIMEOUT, None, False))
        slow = lab.row_of(Path(job) / 'task_2__slow', 'x', [{'ts': t0 + 100, 'gpu_wait_s': 30}])
        self.assertEqual((slow['exception'], slow['score']), ('AgentTimeoutError', 0.0))


class EndedOnCut(unittest.TestCase):
    def test_a_run_whose_last_reply_stopped_at_the_output_limit_is_marked(self):
        job = tempfile.mkdtemp()
        trial(job, 'task_1__cut', {'a': 0}, [])
        trial(job, 'task_2__fine', {'a': 1}, [])
        trial(job, 'task_3__nolog', {'a': 1}, [])
        (Path(job) / 'task_1__cut' / 'agent' / 'pi.txt').write_text(
            '{"type":"message_end","message":{"stopReason":"toolUse"}}\n'
            '{"type":"agent_end","messages":[{"stopReason":"length"}],"willRetry":false}\n{"type":"agent_settled"}\n')
        (Path(job) / 'task_2__fine' / 'agent' / 'pi.txt').write_text(
            '{"stopReason":"length"}\n{"type":"message_end","message":{"stopReason":"stop"}}\n')
        self.assertTrue(lab.row_of(Path(job) / 'task_1__cut', 'x')['ended_on_cut'])
        self.assertFalse(lab.row_of(Path(job) / 'task_2__fine', 'x')['ended_on_cut'])
        self.assertIsNone(lab.row_of(Path(job) / 'task_3__nolog', 'x')['ended_on_cut'])


class ParallelTrials(unittest.TestCase):
    def test_waits_shared_by_parallel_trials_count_once_and_model_calls_come_from_the_trajectory(self):
        job = tempfile.mkdtemp()
        trial(job, 'task_1__a', {'a': 0}, [{'source': 'agent'}, {'source': 'user'}, {'source': 'agent'}],
              end='2026-12-14T00:30:00Z', exception={'exception_type': 'AgentTimeoutError'})
        t0 = lab._time('2026-12-14T00:00:00Z')
        # two trials' calls waited through the same 600 s (another lane had the GPU), then ran 10 s each
        calls = [{'id': 'x', 'ts': t0 + 710, 'seconds': 10, 'gpu_wait_s': 600, 'status': 200},
                 {'id': 'y', 'ts': t0 + 711, 'seconds': 11, 'gpu_wait_s': 600, 'status': 200},
                 {'id': 'z', 'ts': t0 + 900, 'seconds': 5, 'gpu_wait_s': 0, 'status': 200}]
        row = lab.row_of(Path(job) / 'task_1__a', 'x', calls)
        self.assertEqual((row['gpu_wait_s'], row['model_calls']), (600.0, 2))
        self.assertEqual(row['exception'], lab.GPU_WAIT_TIMEOUT)  # 600 s of 1800 s: still a queue timeout


class CutOffWhileWaiting(unittest.TestCase):
    def test_a_wait_the_run_never_saw_end_counts_to_the_runs_end(self):
        job = tempfile.mkdtemp()
        trial(job, 'task_1__cut', {'a': 0}, [], end='2026-12-14T00:30:00Z', exception={'exception_type': 'AgentTimeoutError'})
        t0 = lab._time('2026-12-14T00:00:00Z')
        calls = [{'id': 'a', 'ts': t0 + 50, 'status': 200, 'gpu_wait_s': 0},
                 {'id': 'b', 'ts': t0 + 600, 'wait_open': True}]  # never finished: the run ended at 1800 s
        row = lab.row_of(Path(job) / 'task_1__cut', 'x', calls)
        self.assertEqual((row['gpu_wait_s'], row['model_calls'], row['exception']), (1200.0, 1, lab.GPU_WAIT_TIMEOUT))
