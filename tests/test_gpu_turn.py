"""Safe points before every model call (unit 28c, decision 018): the GPU changes hands between model calls, equal
classes take turns after a time slice, and a pause is never counted as the paused job's own time."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'gpu'))
sys.path.insert(0, str(ROOT))

import lease  # noqa: E402
from gflo import gpu_turn  # noqa: E402
from gflo.worker import ModelWorker  # noqa: E402
from tests.test_gpu_lease import Base  # noqa: E402

LEASE = ROOT / 'ops' / 'gpu' / 'lease.py'


class TimeSlice(Base):
    def setUp(self):
        super().setUp()
        self.gpu.slice_s = 1200

    def test_an_equal_waiter_gets_the_gpu_after_the_holders_slice_and_the_holder_goes_behind_it(self):
        a = self.ask('queue:a', pid=201)
        self.gpu.try_grant(a)
        self.tick()  # b asks later than a: only the slice puts a behind it
        b = self.ask('queue:b', pid=202)
        self.tick(1198)
        self.assertFalse(self.gpu.should_yield(a))
        self.tick(1)
        self.assertTrue(self.gpu.should_yield(a))
        self.assertTrue(self.gpu.yield_turn(a))
        self.assertFalse(self.gpu.try_grant(a))  # behind b now
        self.assertTrue(self.gpu.try_grant(b))
        self.tick(1200)
        self.assertTrue(self.gpu.yield_turn(b))  # and back: they alternate
        self.assertTrue(self.gpu.try_grant(a))

    def test_a_stricter_waiter_does_not_wait_for_the_slice_and_the_holder_keeps_its_place(self):
        a = self.ask('queue:a', pid=201)
        self.gpu.try_grant(a)
        self.tick()
        b = self.ask('queue:b', pid=202)
        f = self.ask('issue:5', 'factory', pid=203)
        self.assertTrue(self.gpu.yield_turn(a))
        self.assertTrue(self.gpu.try_grant(f))
        self.gpu.release(f)
        self.assertFalse(self.gpu.try_grant(b))  # a asked first and kept its place
        self.assertTrue(self.gpu.try_grant(a))

    def test_no_slice_when_nobody_equal_waits_or_slicing_is_off(self):
        a = self.ask('queue:a', pid=201)
        self.gpu.try_grant(a)
        self.tick(5000)
        self.assertFalse(self.gpu.should_yield(a))
        self.ask('queue:b', pid=202)
        self.gpu.slice_s = 0
        self.assertFalse(self.gpu.should_yield(a))


class Lease(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, GPU_LEASE_DIR=self.dir.name, GPU_LEASE_POLL='0.05', GPU_LEASE_BIN=str(LEASE),
                        PYTHONPATH=str(ROOT))

    def tearDown(self):
        self.dir.cleanup()

    def status(self):
        return lease.Gpu(Path(self.dir.name)).status()


class Checkpoint(Lease):
    def test_a_process_whose_sibling_gave_the_gpu_away_waits_too(self):
        gpu = lease.Gpu(Path(self.dir.name))
        job = gpu.request('queue:a', 'batch', pid=os.getpid())
        gpu.try_grant(job)
        factory = gpu.request('issue:5', 'factory', pid=os.getpid())
        self.assertTrue(gpu.yield_turn(job, waiter_pid=os.getpid()))  # the sibling gave way
        gpu.try_grant(factory)
        sibling = subprocess.Popen([sys.executable, str(LEASE), 'checkpoint'], env=dict(self.env, GPU_LEASE_ID=job),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.5)
        self.assertIsNone(sibling.poll(), 'it must not use the GPU while the factory holds it')
        gpu.release(factory)
        self.assertEqual(sibling.wait(timeout=10), 0)
        self.assertEqual(self.status()['holder']['id'], job)


class SafePoint(Lease):
    def test_outside_a_lease_and_on_the_fast_path_nothing_is_asked(self):
        calls = Path(self.dir.name) / 'calls'
        fake = Path(self.dir.name) / 'fake-lease'
        fake.write_text(f'#!/bin/sh\necho x >> {calls}\n')
        fake.chmod(0o755)
        gpu = lease.Gpu(Path(self.dir.name))
        job = gpu.request('queue:a', 'batch', pid=os.getpid())
        gpu.try_grant(job)
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name, 'GPU_LEASE_BIN': str(fake)}, clear=False):
            os.environ.pop('GPU_LEASE_ID', None)
            self.assertEqual(gpu_turn.safe_point(), 0.0)
            os.environ['GPU_LEASE_ID'] = job
            self.assertEqual(gpu_turn.safe_point(), 0.0)  # we hold it and nobody waits
            self.assertFalse(calls.exists())
            gpu.request('issue:5', 'factory', pid=os.getpid())
            gpu_turn.safe_point()  # somebody waits: the lease decides
            self.assertTrue(calls.exists())
            os.environ.pop('GPU_LEASE_ID')

    def test_a_waited_checkpoint_counts_as_a_pause_logged_for_the_job(self):
        fake = Path(self.dir.name) / 'fake-lease'
        fake.write_text('#!/bin/sh\nsleep 0.8\n')
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name, 'GPU_LEASE_BIN': str(fake), 'GPU_LEASE_ID': 'job1'}):
            timer = gpu_turn.Timer()
            before, wall = gpu_turn.paused(), time.time()
            waited = gpu_turn.safe_point()
            self.assertGreaterEqual(waited, 0.8)
            self.assertAlmostEqual(gpu_turn.paused() - before, waited, places=3)
            stamp = timer.stamp()
            self.assertLess(stamp['elapsed_s'], 0.3)
            self.assertGreaterEqual(stamp['paused_s'], 0.8)
            self.assertAlmostEqual(gpu_turn.paused_between(wall - 5, time.time() + 5), waited, places=1)
            self.assertAlmostEqual(gpu_turn.paused_between(wall + 0.4, time.time() + 5), waited - 0.4, places=1)
            self.assertEqual(gpu_turn.paused_between(wall - 5, time.time() + 5, lid='other'), 0.0)

    def test_a_model_call_takes_a_safe_point_and_a_get_does_not(self):
        worker = ModelWorker({'model': 'm', 'endpoint': 'http://127.0.0.1:9'}, None)
        with mock.patch.object(gpu_turn, 'safe_point') as point, mock.patch.object(worker, 'opener') as opener:
            opener.open.return_value.__enter__.return_value.read.return_value = b'{}'
            with mock.patch('json.load', return_value={}):
                worker.request('/v1/models')
                self.assertEqual(point.call_count, 0)
                worker.request('/v1/chat/completions', {'messages': []})
                self.assertEqual(point.call_count, 1)


class Handover(Lease):
    """Real processes: a batch job making model calls under `gpu-lease run` hands the GPU to a factory request at its
    next call, waits, resumes, and its own time leaves the pause out."""

    def test_the_factory_gets_the_gpu_at_the_next_model_call_not_the_end_of_the_task(self):
        out = Path(self.dir.name) / 'job.json'
        job = (f'import json, sys, time\nsys.path.insert(0, {str(ROOT)!r})\nfrom gflo import gpu_turn\n'
               'timer = gpu_turn.Timer()\nfor call in range(30):\n    gpu_turn.safe_point()\n    time.sleep(0.1)  # a model call\n'
               f'json.dump(timer.stamp(), open({str(out)!r}, "w"))\n')
        batch = subprocess.Popen([sys.executable, str(LEASE), 'run', '--name', 'queue:a', '--class', 'batch', '--',
                                  sys.executable, '-c', job], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 10
        while not (self.status()['holder'] or {}).get('name') == 'queue:a' and time.time() < deadline:
            time.sleep(0.05)
        asked = time.time()
        factory = subprocess.run([sys.executable, str(LEASE), 'run', '--name', 'issue:5', '--class', 'factory', '--',
                                  'sleep', '1'], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(factory.returncode, 0, factory.stderr)
        self.assertLess(time.time() - asked, 1 + 1.5, 'granted within about one model call, then ran 1 s')
        self.assertEqual(batch.wait(timeout=30), 0, batch.stderr.read())
        stamp = json.loads(out.read_text())
        self.assertGreaterEqual(stamp['paused_s'], 0.9)
        self.assertLess(stamp['elapsed_s'], 3.0 + 0.9)  # 30 calls of 0.1 s plus overhead, the pause left out
        pauses = [json.loads(line) for line in (Path(self.dir.name) / 'pauses.jsonl').read_text().splitlines()]
        self.assertEqual(len(pauses), 1)


if __name__ == '__main__':
    unittest.main()
