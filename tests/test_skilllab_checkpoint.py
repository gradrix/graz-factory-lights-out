"""Skills-lab checkpoint (unit 31): what the steward pings about besides the void-task alert."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import checkpoint  # noqa: E402


def lab_with_cell(rows, log='harbor t exit 0\n', age_h=0.0, done=False):
    lab = Path(tempfile.mkdtemp())
    d = lab / 'runs' / 'e1-search-none'
    d.mkdir(parents=True)
    (lab / 'lists').mkdir()
    (lab / 'lists' / 't.txt').write_text('a\nb\n')
    d.joinpath('cell.json').write_text(json.dumps({'arm': 'none', 'tasks': str(lab / 'lists' / 't.txt')}))
    d.joinpath('rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    d.joinpath('harbor.log').write_text(log + (f'cell none exit 0, {len(rows)} rows\n' if done else ''))
    then = time.time() - age_h * 3600
    os.utime(d / 'harbor.log', (then, then))
    return lab, d


def keys(found):
    return sorted(p['key'].split(':')[0] for p in found)


class Checkpoint(unittest.TestCase):
    def test_a_healthy_running_cell_raises_nothing(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}] * 8)
        self.assertEqual(checkpoint.problems(lab, running=[str(d)], free_gb=500), [])

    def test_failing_runs_are_reported(self):
        rows = [{'task': 'a', 'score': 1.0}] * 4 + [{'task': 'b', 'score': None, 'exception': 'AgentSetupError'}] * 4
        lab, d = lab_with_cell(rows)
        found = checkpoint.problems(lab, running=[str(d)], free_gb=500)
        self.assertEqual(keys(found), ['failing'])
        self.assertIn('4 of 8', found[0]['text'])

    def test_model_calls_failing_at_the_server_are_reported(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}] * 8)
        now = time.time()
        d.joinpath('calls.jsonl').write_text(''.join(json.dumps({'ts': now, 'status': st}) + '\n'
                                                     for st in [200] * 30 + [499] * 3 + [500] * 2))
        self.assertEqual(keys(checkpoint.problems(lab, running=[str(d)], free_gb=500)), ['calls'])
        d.joinpath('calls.jsonl').write_text(''.join(json.dumps({'ts': now, 'status': 200}) + '\n' for _ in range(30)))
        self.assertEqual(keys(checkpoint.problems(lab, running=[str(d)], free_gb=500)), [])

    def test_many_runs_ending_on_a_reply_cut_are_reported(self):
        rows = [{'task': 'a', 'score': 1.0}] * 5 + [{'task': 'b', 'score': 0.0, 'ended_on_cut': True}] * 3
        lab, d = lab_with_cell(rows)
        self.assertEqual(keys(checkpoint.problems(lab, running=[str(d)], free_gb=500)), ['cut'])

    def test_gpu_queue_voids_are_not_failures(self):
        rows = [{'task': 'a', 'score': 1.0}] * 4 + [{'task': 'b', 'score': None, 'exception': 'timed out waiting for the GPU'}] * 4
        lab, d = lab_with_cell(rows)
        self.assertEqual(checkpoint.problems(lab, running=[str(d)], free_gb=500), [])

    def test_a_running_cell_whose_log_stopped_moving_is_stalled(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}], age_h=5)
        self.assertIn('stalled', keys(checkpoint.problems(lab, running=[str(d)], free_gb=500)))

    def test_a_cell_that_just_started_has_no_log_yet_and_is_not_stalled(self):
        lab, d = lab_with_cell([])
        (d / 'harbor.log').unlink()
        self.assertEqual(checkpoint.problems(lab, running=[str(d)], free_gb=500), [])

    def test_an_abandoned_cell_that_no_runner_is_working_on_is_not_stalled(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}], age_h=5)
        self.assertEqual(checkpoint.problems(lab, running=[], free_gb=500), [])

    def test_no_finished_task_anywhere_for_hours_while_cells_run(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}])
        (d / 'done').mkdir()
        (d / 'done' / 'a').touch()
        old = time.time() - 9 * 3600
        os.utime(d / 'done' / 'a', (old, old))
        self.assertIn('no-progress', keys(checkpoint.problems(lab, running=[str(d)], free_gb=500)))

    def test_low_disk_planner_errors_and_a_stopped_screen(self):
        lab, d = lab_with_cell([{'task': 'a', 'score': 1.0}], done=True)
        (lab / 'runner.log').write_text(time.strftime('%F %T') + ' [build] plan failed\n')
        (lab / 'experiments').mkdir()
        (lab / 'experiments' / 'scr.json').write_text(json.dumps(
            {'name': 'scr', 'stage': 'done', 'screen_result': {'headroom': 3, 'stopped': 'too few headroom tasks'}}))
        self.assertEqual(keys(checkpoint.problems(lab, running=[], free_gb=30)), ['disk', 'planner', 'screen'])

    def test_old_planner_errors_are_forgotten(self):
        lab, d = lab_with_cell([], done=True)
        (lab / 'runner.log').write_text('2026-01-01 00:00:00 plan failed\n')
        self.assertEqual(checkpoint.problems(lab, running=[], free_gb=500), [])


if __name__ == '__main__':
    unittest.main()

class RetryLoops(unittest.TestCase):
    def test_idle_retry_and_recovery(self):
        lab, d = lab_with_cell([])
        stamp = time.strftime('%F %T')
        log = lab/'runner.log'
        line = f'{stamp} [build] cell stopped (exit 1); it resumes after a pause\n'
        log.write_text(line*2)
        self.assertIn('retry',keys(checkpoint.problems(lab,running=[],free_gb=500)))
        log.write_text(line*2+f'{stamp} [build] runner start (code code-abc)\n')
        self.assertNotIn('retry',keys(checkpoint.problems(lab,running=[],free_gb=500)))
        log.write_text(f'{stamp} [build] snapshot conflict in bench\n'*2)
        self.assertIn('retry',keys(checkpoint.problems(lab,running=[],free_gb=500)))
