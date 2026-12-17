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


class StrictAdmission(unittest.TestCase):
    def test_strict_only_blocks_unavailable_leases(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {
            "GPU_LEASE_ID": "held", "GPU_LEASE_BIN": root + "/missing", "GPU_LEASE_DIR": root
        }):
            self.assertEqual(gpu_turn.safe_point(), 0)
            with self.assertRaises(RuntimeError):
                gpu_turn.safe_point(strict=True)
            with mock.patch.object(gpu_turn, "_lost", True), mock.patch.object(os, "access", return_value=True):
                with self.assertRaises(RuntimeError):
                    gpu_turn.safe_point(strict=True)


class TimeSlice(Base):
    def setUp(self):
        super().setUp()
        self.gpu.slice_s = 1200

    def test_batch_llms_rotate_only_at_a_drained_five_minute_boundary(self):
        a = self.ask("skills:a")
        self.gpu.try_grant(a)
        b = self.ask("skills:b")
        self.tick(299)
        self.assertFalse(self.gpu.should_yield(a))
        self.tick()
        self.assertTrue(self.gpu.should_yield(a))
        self.assertFalse(self.gpu.yield_turn(a, drained=False))
        self.assertTrue(self.gpu.yield_turn(a))
        self.assertTrue(self.gpu.try_grant(b))

    def test_an_equal_waiter_gets_the_gpu_after_the_holders_slice_and_the_holder_goes_behind_it(self):
        a = self.ask('queue:a', kind='media', pid=201)
        self.gpu.try_grant(a)
        self.tick()  # b asks later than a: only the slice puts a behind it
        b = self.ask('queue:b', kind='media', pid=202)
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


    def test_the_slice_counts_from_the_grant_not_from_the_request(self):
        other = self.ask('queue:x', pid=200)
        self.gpu.try_grant(other)
        self.tick()
        a = self.ask('queue:a', pid=201)
        self.tick(5000)  # a waited a long time for its turn
        self.gpu.release(other)
        self.assertTrue(self.gpu.try_grant(a))
        self.tick()
        self.ask('queue:b', pid=202)
        self.assertFalse(self.gpu.should_yield(a))

    def test_a_stricter_interruption_does_not_reset_the_holders_slice(self):
        a = self.ask('queue:a', pid=201)
        self.gpu.try_grant(a)
        self.tick(100)
        f = self.ask('issue:5', 'factory', pid=203)
        self.assertTrue(self.gpu.yield_turn(a))
        self.assertTrue(self.gpu.try_grant(f))
        self.tick(60)
        self.gpu.release(f)
        self.assertTrue(self.gpu.try_grant(a))
        self.tick()
        self.ask('queue:b', pid=202)
        self.tick(198)
        self.assertFalse(self.gpu.should_yield(a))  # 100 + 199 s of its own
        self.tick(1)
        self.assertTrue(self.gpu.should_yield(a))

    def test_ready_batch_gets_one_turn_under_sustained_factory_pressure(self):
        main = self.ask('skills:night','factory')
        self.gpu.try_grant(main)
        batch = self.ask('trial:one')
        self.tick(299)
        self.assertFalse(self.gpu.try_grant(batch))
        self.assertFalse(self.gpu.should_yield(main))
        self.tick()
        self.gpu.try_grant(batch)
        self.assertFalse(self.gpu.yield_turn(main,drained=False))
        self.assertFalse(self.gpu.try_grant(batch))
        self.assertTrue(self.gpu.yield_turn(main))
        self.assertTrue(self.gpu.try_grant(batch))
        with self.assertRaises(ValueError):
            self.ask('nested','factory',parent=batch)
        self.tick(60)
        owner = self.ask('owner','interactive')
        self.assertTrue(self.gpu.yield_turn(batch))
        self.assertTrue(self.gpu.try_grant(owner))
        self.gpu.release(owner)
        self.assertTrue(self.gpu.try_grant(batch))
        self.tick(60)
        self.assertTrue(self.gpu.yield_turn(batch))
        self.assertTrue(self.gpu.try_grant(main))
        self.assertEqual(self.gpu.status()['waiting'][0]['cls'],'batch')

    def test_recent_source_usage_breaks_ties_and_sleepers_do_not_age(self):
        first = self.ask('skills:old')
        self.gpu.try_grant(first)
        self.tick(200)
        self.gpu.release(first)
        main = self.ask('build:work','factory')
        self.gpu.try_grant(main)
        old = self.ask('skills:new')
        sleeping = self.ask('other:sleep')
        self.gpu.idle(sleeping)
        self.tick(10)
        other = self.ask('trial:one')
        self.tick(280)
        for lid in (old,other):
            self.gpu.try_grant(lid)
        self.tick(20)
        self.assertTrue(self.gpu.yield_turn(main))
        self.assertTrue(self.gpu.try_grant(other))
        self.assertFalse(self.gpu.try_grant(sleeping))

    def test_the_default_slice_is_20_minutes(self):
        with mock.patch.dict(os.environ):
            os.environ.pop('GPU_LEASE_SLICE', None)
            self.assertEqual(lease.Gpu(Path(self.tmp.name)).slice_s, 1200)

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
    def test_legacy_relay_waits_for_drain_before_shorter_handoff(self):
        gpu = lease.Gpu(Path(self.dir.name))
        job = gpu.request('skills:night','factory',pid=os.getpid())
        gpu.try_grant(job)
        batch = gpu.request('experiment',pid=os.getpid())
        with gpu._state() as state:
            state['holder']['granted'] -= 310
            state['waiting'][0]['phase_since'] -= 310
        self.assertFalse(gpu.try_grant(batch))
        self.assertTrue(gpu.should_yield(job))
        env = dict(self.env,GPU_LEASE_ID=job)
        env.pop('GFLO_DRAINED_CHECKPOINT',None)
        cmd = [sys.executable,str(LEASE),'checkpoint']
        subprocess.run(cmd,env=env,check=True,timeout=4)
        self.assertEqual(self.status()['holder']['id'],job)
        with subprocess.Popen(cmd,env=dict(env,GFLO_DRAINED_CHECKPOINT='1')) as child:
            try:
                for _ in range(60):
                    if gpu.try_grant(batch):
                        break
                    time.sleep(.03)
                self.assertEqual(self.status()['holder']['id'],batch)
                self.assertIsNone(child.poll())
            finally:
                gpu.release(batch)
            self.assertEqual(child.wait(timeout=4),0)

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
    def test_bad_rows_do_not_abort_or_replace_valid_deadline_evidence(self):
        from gflo.budget import Budget
        good={'lease':'j','pid':13,'from':1,'to':4}
        bad=[None,[],{'lease':'j'},dict(good,to='10'),dict(good,to=0),
             dict(good,to=float('inf')),dict(good,pid=[]),dict(good,pid=True),
             dict(good,**{'from':False}),dict(good,**{'from':-10**400}),
             dict(lease='j',pid=10**100,**{'from':4})]
        root=Path(self.dir.name)
        log=root/'pauses.jsonl'
        log.write_bytes(b'\xff\n'+b'\n'.join(json.dumps(r).encode() for r in
                        [good,*bad,{'lease':'j','from':6,'to':7}]))
        with mock.patch.dict(os.environ,GPU_LEASE_DIR=self.dir.name,GPU_LEASE_ID='j'), \
                mock.patch.object(time,'time',return_value=9):
            self.assertEqual(Budget(root/'b')._deadline(dict(starts={'':0},deadline=10)),14)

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


    def test_a_pause_in_progress_already_counts_for_a_parent(self):
        fake = Path(self.dir.name) / 'fake-lease'
        fake.write_text('#!/bin/sh\nsleep 2\n')
        fake.chmod(0o755)
        env = dict(self.env, GPU_LEASE_BIN=str(fake), GPU_LEASE_ID='job1')
        wall = time.time()
        child = subprocess.Popen([sys.executable, '-c', 'from gflo import gpu_turn; gpu_turn.safe_point()'], env=env, cwd=ROOT)
        time.sleep(1.2)
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name}):
            during = gpu_turn.paused_between(wall, time.time(), lid='job1')
            child.wait(timeout=10)
            after = gpu_turn.paused_between(wall, time.time(), lid='job1')
        self.assertGreater(during, 0.6)
        self.assertGreaterEqual(after, 1.9)

    def test_overlapping_pauses_count_once_and_a_dead_open_pause_not_at_all(self):
        log = Path(self.dir.name) / 'pauses.jsonl'
        log.write_text('\n'.join(json.dumps(r) for r in [
            {'lease': 'j', 'pid': 1, 'from': 100.0}, {'lease': 'j', 'pid': 1, 'from': 100.0, 'to': 110.0},
            {'lease': 'j', 'pid': 2, 'from': 105.0}, {'lease': 'j', 'pid': 2, 'from': 105.0, 'to': 115.0},
            {'lease': 'j', 'pid': 999999999, 'from': 120.0},  # its process is gone: cut off, counts nothing
            {'lease': 'k', 'pid': 3, 'from': 100.0, 'to': 200.0}]) + '\n')
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name}):
            self.assertAlmostEqual(gpu_turn.paused_between(0, 1000, lid='j'), 15.0)
            self.assertAlmostEqual(gpu_turn.paused_between(108, 112, lid='j'), 4.0)

    def test_an_open_pause_of_a_reused_pid_counts_nothing(self):
        log = Path(self.dir.name) / 'pauses.jsonl'
        me = os.getpid()  # alive, but started at another time than the process that logged the open pause
        log.write_text(json.dumps({'lease': 'j', 'pid': me, 'pstart': gpu_turn._proc_start(me) + 1, 'from': time.time() - 5}) + '\n')
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name}):
            self.assertEqual(gpu_turn.paused_between(0, time.time() + 1, lid='j'), 0.0)
            log.write_text(json.dumps({'lease': 'j', 'pid': me, 'pstart': gpu_turn._proc_start(me), 'from': time.time() - 5}) + '\n')
            self.assertGreater(gpu_turn.paused_between(0, time.time() + 1, lid='j'), 4.5)  # the same process: still waiting

    def test_an_interrupted_wait_still_closes_its_pause(self):
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name, 'GPU_LEASE_BIN': str(LEASE), 'GPU_LEASE_ID': 'j'}), \
                mock.patch.object(gpu_turn.subprocess, 'run', side_effect=KeyboardInterrupt), \
                mock.patch.object(gpu_turn, '_clear', return_value=False):
            with self.assertRaises(KeyboardInterrupt):
                gpu_turn.safe_point()
        records = [json.loads(line) for line in (Path(self.dir.name) / 'pauses.jsonl').read_text().splitlines()]
        self.assertEqual(['to' in r for r in records], [False, True])

    def test_a_reaped_lease_is_reported_once_and_safe_points_stop(self):
        lease.Gpu(Path(self.dir.name)).request('someone', 'factory', pid=os.getpid())  # somebody waits: no fast path
        done = subprocess.run([sys.executable, str(LEASE), 'checkpoint'], env=dict(self.env, GPU_LEASE_ID='gone'),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 75)
        calls = []
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name, 'GPU_LEASE_BIN': str(LEASE), 'GPU_LEASE_ID': 'gone'}), \
                mock.patch.object(gpu_turn, '_lost', False), \
                mock.patch.object(gpu_turn.subprocess, 'run', side_effect=lambda *a, **k: calls.append(1) or subprocess.CompletedProcess(a, 75)):
            gpu_turn.safe_point()
            gpu_turn.safe_point()
        self.assertEqual(len(calls), 2)  # the checkpoint, then one attempt to ask again; then no more safe points

    def test_a_reaped_job_asks_again_under_its_name_and_class_and_holds_the_new_lease(self):
        env = {'GPU_LEASE_DIR': self.dir.name, 'GPU_LEASE_BIN': str(LEASE), 'GPU_LEASE_ID': 'gone', 'GPU_LEASE_POLL': '0.05',
               'GPU_LEASE_NAME': 'change:o-lab-1', 'GPU_LEASE_CLASS': 'factory', 'GPU_LEASE_KIND': 'llm'}
        with mock.patch.dict(os.environ, env), mock.patch.object(gpu_turn, '_lost', False):
            gpu_turn.safe_point()
            new = os.environ['GPU_LEASE_ID']
            self.assertFalse(gpu_turn._lost)
        holder = self.status()['holder']
        self.assertEqual((holder['id'], holder['name'], holder['cls'], holder['pid']), (new, 'change:o-lab-1', 'factory', os.getpid()))
        self.assertNotEqual(new, 'gone')

    def test_the_pause_log_is_trimmed_to_recent_pauses_and_live_leases(self):
        log = Path(self.dir.name) / 'pauses.jsonl'
        old = time.time() - 10 * 86400
        log.write_text(''.join(json.dumps(r) + '\n' for r in (
            {'lease': 'dead', 'pid': 1, 'from': old, 'to': old + 5},
            {'lease': 'live', 'pid': 1, 'from': old},
            {'lease': 'dead', 'pid': 1, 'from': time.time() - 60, 'to': time.time() - 50})))
        (Path(self.dir.name) / 'state.json').write_text(json.dumps({'holder': {'id': 'live'}, 'waiting': []}))
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name}), mock.patch.object(gpu_turn, 'PAUSE_LOG_MAX', 10):
            gpu_turn._log({'lease': 'live', 'pid': 1, 'from': time.time()})
        kept = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([(r['lease'], r['from'] == old) for r in kept], [('live', True), ('dead', False), ('live', False)])
    def test_a_model_call_takes_a_safe_point_and_a_get_does_not(self):
        worker = ModelWorker({'model': 'm', 'endpoint': 'http://127.0.0.1:9'}, None)
        with mock.patch.object(gpu_turn, 'safe_point') as point, mock.patch.object(worker, 'opener') as opener:
            opener.open.return_value.__enter__.return_value.read.return_value = b'{}'
            with mock.patch('json.load', return_value={}):
                worker.request('/v1/models')
                self.assertEqual(point.call_count, 0)
                worker.request('/v1/chat/completions', {'messages': []})
                self.assertEqual(point.call_count, 1)



class Idle(Lease):
    """Unit 28f: a holder working on the CPU (tests, setup) marks its lease idle; a stricter request arriving at any time
    during that work takes the GPU at once, and the holder waits for its turn at its next model call."""

    def gpu(self):
        return lease.Gpu(Path(self.dir.name), alive=lambda pid, start=None: True)

    def test_a_stricter_request_takes_an_idle_holders_gpu_and_the_holder_keeps_its_place(self):
        gpu = self.gpu()
        job = gpu.request('queue:a', 'batch', pid=1)
        gpu.try_grant(job)
        self.assertTrue(gpu.idle(job))
        factory = gpu.request('issue:5', 'factory', pid=2)
        self.assertTrue(gpu.try_grant(factory))
        state = gpu.status()
        self.assertEqual((state['holder']['id'], [w['id'] for w in state['waiting']]), (factory, [job]))
        self.assertIn('idle', state['waiting'][0])  # still on the CPU: parked
        self.assertFalse(gpu.try_grant(job))
        gpu.release(factory)
        self.assertFalse(gpu.try_grant(job))  # not handed a GPU it is not using (2026-12-15: 6.6 min unused)
        other = gpu.request('queue:b', 'batch', pid=3)
        self.assertTrue(gpu.try_grant(other))  # a job that wants the GPU goes past the parked one
        gpu.release(other)
        gpu.idle(job, on=False)  # its next model call
        self.assertTrue(gpu.try_grant(job))

    def test_a_busy_holder_or_an_equal_request_within_the_slice_is_not_interrupted(self):
        gpu = self.gpu()
        job = gpu.request('queue:a', 'batch', pid=1)
        gpu.try_grant(job)
        factory = gpu.request('issue:5', 'factory', pid=2)
        self.assertFalse(gpu.try_grant(factory))  # not idle: it waits for a safe point as before
        gpu.release(factory)
        gpu.idle(job)
        other = gpu.request('queue:b', 'batch', pid=3)
        self.assertFalse(gpu.try_grant(other))  # equal class, slice not used up
        gpu.idle(job, on=False)
        self.assertNotIn('idle', gpu.status()['holder'])

    def test_the_fast_path_is_not_taken_while_idle_so_the_next_model_call_clears_the_mark(self):
        gpu = self.gpu()
        job = gpu.request('queue:a', 'batch', pid=os.getpid())
        gpu.try_grant(job)
        with mock.patch.dict(os.environ, {'GPU_LEASE_DIR': self.dir.name}, clear=False):
            self.assertTrue(gpu_turn._clear(job))
            gpu.idle(job)
            self.assertFalse(gpu_turn._clear(job))
        done = subprocess.run([sys.executable, str(LEASE), 'checkpoint'], env=dict(self.env, GPU_LEASE_ID=job),
                              capture_output=True, text=True, timeout=10)  # the safe point before a model call
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('idle', self.status()['holder'])  # in use again: a later request waits for a safe point

    def test_a_request_arriving_during_cpu_work_gets_the_gpu_at_once_not_after_it(self):
        out = Path(self.dir.name) / 'job.json'
        job = (f'import json, sys, time\nsys.path.insert(0, {str(ROOT)!r})\nfrom gflo import gpu_turn\n'
               'gpu_turn.step_aside()\ntime.sleep(3)  # the tests run on the CPU\n'
               'waited = gpu_turn.safe_point()  # the next model call\n'
               f'json.dump({{"waited": waited}}, open({str(out)!r}, "w"))\n')
        batch = subprocess.Popen([sys.executable, str(LEASE), 'run', '--name', 'queue:a', '--class', 'batch', '--',
                                  sys.executable, '-c', job], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 10
        while not (self.status()['holder'] or {}).get('idle') and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)  # well into the CPU work
        asked = time.time()
        factory = subprocess.run([sys.executable, str(LEASE), 'run', '--name', 'issue:5', '--class', 'factory', '--',
                                  'sleep', '4'], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(factory.returncode, 0, factory.stderr)
        self.assertLess(time.time() - asked, 4 + 1.0, 'granted at once, not after the 3 s of CPU work')
        self.assertEqual(batch.wait(timeout=30), 0, batch.stderr.read())
        self.assertGreater(json.loads(out.read_text())['waited'], 0.5)  # its model call waited for the factory


class CpuPhases(unittest.TestCase):
    """Every CPU-only phase of a coding task marks the lease idle on the line before it."""

    def before(self, path, call):
        lines = (ROOT / path).read_text().splitlines()
        return lines[next(i for i, line in enumerate(lines) if call in line) - 1]

    def test_commands_checks_acceptance_and_the_base_suite_mark_idle_first(self):
        for path, call in (('gflo/worker.py', "self.sandbox.execute(workspace, ['sh', '-lc', args['command']]"),
                           ('gflo/worker.py', 'self.sandbox.verify(workspace, task'),
                           ('gflo/runner.py', 'verdict = self._verify('),
                           ('gflo/taskinit.py', 'outcomes, seconds = base_outcomes(')):
            self.assertIn('gpu_turn.step_aside()', self.before(path, call), f'{path}: {call}')


def pause_then_fail(*args, **kwargs):
    """A model call during which the job gave the GPU away for 0.3 s, then failed (rows take the error path)."""
    time.sleep(0.3)
    gpu_turn._paused += 0.3
    raise RuntimeError('model down')


class TimingConsumers(unittest.TestCase):
    """Every place that measures a job's own time leaves the pauses out (review of 71dea77: these were untested)."""

    def assertPausedRow(self, row):
        self.assertAlmostEqual(row['paused_s'], 0.3, places=1)
        self.assertLess(row['elapsed_s'], 0.2)

    def test_benchmark_item_rows(self):
        sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))
        import plan
        import research
        import rolebench
        with mock.patch.object(rolebench, 'complete', pause_then_fail):
            self.assertPausedRow(rolebench.qa_row(None, {}, 'i', {'objective': 'o', 'patch': 'p', 'files': {}, 'label': 'correct'}, skill=''))
        with mock.patch.object(research, 'ask', pause_then_fail):
            self.assertPausedRow(research.research_row(None, {}, {'id': 'i', 'kind': 'definition'}, None))
        with mock.patch.object(plan.research, 'ask', pause_then_fail):
            self.assertPausedRow(plan.plan_row(None, {}, {'id': 'i', 'gold_files': []}, '/nonexistent'))

    def test_rolebench_preflight_takes_a_safe_point_before_its_request(self):
        sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))
        import rolebench
        events = []
        with tempfile.NamedTemporaryFile('w') as key:
            key.write('k')
            key.flush()
            with mock.patch.object(rolebench.gpu_turn, 'safe_point', lambda: events.append('safe')), \
                    mock.patch.object(rolebench.urllib.request, 'build_opener') as opener, \
                    mock.patch.object(rolebench.json, 'load', lambda response: events.append('ask')):
                rolebench.preflight({'model': 'm', 'reasoning': 'high', 'api_key_file': key.name, 'endpoint': 'http://x'})
        self.assertEqual(events, ['safe', 'ask'])

    def test_the_speed_probe_takes_its_safe_point_outside_the_load_and_the_timed_answer(self):
        sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))
        import serve_probe
        events = []

        def ask(body, timeout=None):
            events.append('ask')
            return {'timings': {'prompt_n': 1, 'prompt_ms': 1, 'predicted_n': 1, 'predicted_ms': 1}}
        with tempfile.TemporaryDirectory() as root, mock.patch.object(serve_probe.gpu_turn, 'safe_point', lambda: events.append('safe')):
            serve_probe.speed(Path(root) / 'kept', ['a', 'b'], ask=ask)
        self.assertEqual(events, ['safe', 'ask', 'ask'] * 2)

    def test_the_verdict_probe_times_only_its_request(self):
        sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))
        import serve_probe
        items = [('t/a', {'objective': '', 'patch': '', 'files': {}, 'label': 'correct'})]
        events = []

        def ask(body, timeout=None):
            events.append('ask')
            return {'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}], 'usage': {'completion_tokens': 1}}

        def slow_safe_point():
            events.append('safe')
            time.sleep(0.3)
        with tempfile.TemporaryDirectory() as root, mock.patch.object(serve_probe, 'ask', ask), \
                mock.patch.object(serve_probe.gpu_turn, 'safe_point', slow_safe_point), mock.patch('qa_items.load', return_value=items):
            out = Path(root) / 'rows.jsonl'
            serve_probe.verdicts('items', out, ['m'], count=2)
            rows = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual(events[:2], ['safe', 'ask'])
        self.assertTrue(rows and all(r['seconds'] < 0.2 for r in rows))

    def test_the_coders_attempt_budget_and_elapsed_leave_the_pause_out(self):
        from tests.test_worker import FakeSandbox
        offset, real = [0.0], time.monotonic
        replies = iter([
            {'choices': [{'message': {'role': 'assistant', 'tool_calls': [{'id': '1', 'function': {'name': 'run', 'arguments': '{"command": "true"}'}}]}}]},
            {'choices': [{'message': {'role': 'assistant', 'content': 'Done'}, 'finish_reason': 'stop'}]}])

        def request(*args, **kwargs):  # the first call waited 2000 s for the GPU (a factory job ran meanwhile)
            if offset[0] == 0:
                offset[0] = 2000.0
                gpu_turn._paused += 2000.0
            return next(replies)
        with tempfile.TemporaryDirectory() as directory, mock.patch('time.monotonic', lambda: real() + offset[0]):
            workspace = Path(directory) / 'workspace'
            workspace.mkdir()
            worker = ModelWorker({'endpoint': 'http://127.0.0.1:18000', 'model': 'test'}, FakeSandbox())
            worker.request = request
            result = worker(workspace, {'objective': 'Fix', 'max_turns': 8, 'checks': []}, None, 1)
        self.assertEqual(result['summary'], 'Done')  # not "30-minute attempt budget exhausted"
        self.assertAlmostEqual(result['paused_s'], 2000.0)
        self.assertLess(result['elapsed_s'], 60)

    def test_drive_extends_the_task_limit_by_pauses_and_leaves_them_out_of_elapsed(self):
        from argparse import Namespace
        from ops.delivery import drive
        popen = subprocess.Popen
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / 'tasks' / 'c1').mkdir(parents=True)
            (root / 'tasks' / 'c1' / 'environment.txt').write_text('env\n')
            (root / 'config.json').write_text('{}')
            args = Namespace(config=str(root / 'config.json'), state=str(root / 'state'), tasks=str(root / 'tasks'),
                             store='store', mined='mined', steps=None, timeout=1)
            # the task runs 2 s, of which all but 0.2 s were pauses: within its 1 s limit of its own time
            with mock.patch.object(drive.subprocess, 'Popen', lambda command, **kw: popen(['sleep', '2'], **kw)), \
                    mock.patch.object(drive.gpu_turn, 'paused_between', lambda start, end, lid=None: max(0.0, end - start - 0.2)):
                row = drive.run(args, 'c1', 'single')
        self.assertEqual(row['exit_code'], 0)
        self.assertGreater(row['paused_s'], 1.5)
        self.assertLess(row['elapsed_s'], 0.5)

    def test_drive_measures_the_pause_before_it_kills_a_task_over_its_limit(self):
        from argparse import Namespace
        from ops.delivery import drive
        popen, order = subprocess.Popen, []
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / 'tasks' / 'c1').mkdir(parents=True)
            (root / 'tasks' / 'c1' / 'environment.txt').write_text('env\n')
            (root / 'config.json').write_text('{}')
            args = Namespace(config=str(root / 'config.json'), state=str(root / 'state'), tasks=str(root / 'tasks'),
                             store='store', mined='mined', steps=None, timeout=1)
            kill = drive.os.killpg
            # the task's last pause (0.5 s) is still open: it counts while the task lives, and its record dies with it
            with mock.patch.object(drive.subprocess, 'Popen', lambda command, **kw: popen(['sleep', '30'], **kw)), \
                    mock.patch.object(drive.gpu_turn, 'paused_between', lambda *a, **k: 0.0 if order else 0.5), \
                    mock.patch.object(drive.os, 'killpg', lambda *a: order.append('kill') or kill(*a)):
                row = drive.run(args, 'c1', 'single')
        self.assertEqual(row['exit_code'], 'timeout')
        self.assertEqual(row['paused_s'], 0.5)  # measured before the kill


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
        self.assertEqual(len([p for p in pauses if 'to' in p and p['to'] - p['from'] >= 0.5]), 1)  # one real pause (opened, closed)


if __name__ == '__main__':
    unittest.main()
