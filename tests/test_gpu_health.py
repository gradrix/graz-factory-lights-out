import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops/gpu'))
import lease
import watch


class Health(unittest.TestCase):
    def test_history_skips_polling_tracks_wait_and_reaping(self):
        with tempfile.TemporaryDirectory() as root:
            clock = [100]
            gpu = lease.Gpu(root, clock=lambda: clock[0])
            log = Path(root) / 'events.jsonl'
            lid = gpu.request('job', ttl=20)
            clock[0] += 3
            self.assertTrue(gpu.try_grant(lid))
            gpu.renew(lid)
            gpu.status()
            gpu.idle(lid)
            clock[0] += 25
            self.assertIsNone(gpu.status()['holder'])
            events = list(map(json.loads, log.read_text().splitlines()))
            self.assertEqual([e['phase'] for e in events], ['queued', 'held', 'idle', 'reaped'])
            self.assertEqual(events[1]['seconds'], 3)
            log.unlink()
            log.mkdir()
            gpu.release(gpu.request('history unavailable', pid=os.getpid()))
            self.assertEqual(gpu.status()['waiting'], [])

    def test_turn_estimate_uses_grant_even_after_idle(self):
        a = dict(id="a", name="first", cls="batch", kind="llm", ts=0, granted=100, phase_since=280)
        state = dict(holder=a, waiting=[dict(a, id="b")])
        report = watch.observe(state, {}, {}, 300, 300, "boot")
        self.assertEqual(report["handoff_s"], 100)
        a["nested"] = [dict(id="child")]
        self.assertIsNone(watch.observe(state, {}, {}, 300, 300, "boot")["handoff_s"])

    def test_watchdog(self):
        holder = dict(id='a', cls='batch', name='first', ts=50)
        waiter = dict(holder, id='b')
        state = dict(holder=holder, waiting=[waiter])
        metrics = {'gflo_gpu{field="utilization_percent"}': 0}
        report = {}
        for t in range(100, 401, 30):
            report = watch.observe(state, report, metrics, t, t, 'boot')
        self.assertIn('Runnable', report['alarm'])
        for changes in [{'gflo_llm_n_decode_total': 1}, {'gflo_gpu{field="utilization_percent"}': 75}]:
            self.assertFalse(watch.observe(state, report, metrics | changes, 430, 430, 'boot')['alarm'])
        self.assertIn('stale', watch.observe(state, report, {}, 430, 430, 'boot')['alarm'])
        self.assertFalse(watch.observe(state, report, metrics, 430, 430, 'reboot')['alarm'])
        self.assertFalse(watch.observe(state, report, metrics, 600, 600, 'boot')['alarm'])
        waiter['idle'] = 401
        self.assertFalse(watch.observe(state, report, metrics, 430, 430, 'boot')['alarm'])

    def test_quiet_time_starts_with_demand_and_long_wait_survives_missing_metrics(self):
        holder = dict(id='job', cls='batch', name='first', ts=0)
        state = dict(holder=holder, waiting=[])
        metrics = {'gflo_gpu{field="utilization_percent"}': 0}
        report = watch.observe(state, {}, metrics, 0, 0, 'boot')
        state['waiting'].append(dict(holder, id='other', ts=30))
        for t in range(30, 301, 30):
            report = watch.observe(state, report, metrics, t, t, 'boot')
        self.assertEqual(report['seconds'], 270)
        self.assertFalse(report['alarm'])
        state['waiting'][0]['cls'] = 'factory'
        alarm = watch.observe(state, report, {}, 1830, 1830, 'boot')['alarm']
        self.assertIn('30 minutes', alarm)
        self.assertIn('stale', alarm)

    def test_batch_work_taking_turns_warns_only_after_three_hours(self):
        busy = {'gflo_gpu{field="utilization_percent"}': 90}
        holder = dict(id='job', cls='batch', name='first', ts=0)
        state = dict(holder=holder, waiting=[dict(holder, id='other', name='second', ts=0)])
        self.assertFalse(watch.observe(state, {}, busy, 1830, 1830, 'boot')['alarm'])
        self.assertIn('3 hours', watch.observe(state, {}, busy, 3 * 3600 + 5, 3 * 3600 + 5, 'boot')['alarm'])

    def test_recovery_resets_missing_telemetry_debounce(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, body in [('date', 'echo "$T"'), ('ssh', 'echo "$A"'), ('curl', 'echo "$T" >> "$HOME/out"')]:
                stub = root / name
                stub.write_text('#!/bin/bash\n' + body + '\n')
                stub.chmod(0o700)
            for t in (0, 299, 300, 330, 360):
                alarm = 'Runnable work waiting' if t == 330 else 'GPU metrics missing'
                env = dict(os.environ, HOME=tmp, PATH=tmp + ':' + os.environ['PATH'], XDG_STATE_HOME=tmp,
                           GFLO_NTFY_TOKEN_FILE='/dev/null', T=str(t), A=alarm)
                subprocess.run(['bash', 'ops/gpu/monitor.sh'], check=True, env=env,
                               cwd=Path(__file__).resolve().parents[1], capture_output=True)
            self.assertEqual((root / 'out').read_text().splitlines(), ['300', '330'])

class IdleLoan(unittest.TestCase):
    def test_idle_loan_countdown_and_return(self):
        with tempfile.TemporaryDirectory() as root:
            clock = [100]
            gpu = lease.Gpu(root, clock=lambda: clock[0])
            first = gpu.request('first', ttl=60)
            self.assertTrue(gpu.try_grant(first))
            gpu.idle(first)
            second = gpu.request('second', ttl=60)
            clock[0] += 4
            self.assertFalse(gpu.try_grant(second))
            state = gpu.status()
            metrics = {'gflo_gpu{field="utilization_percent"}': 0}
            self.assertEqual(watch.observe(state, {}, metrics, 104, 104, 'boot')['handoff_s'], 1)
            clock[0] += 1
            self.assertTrue(gpu.try_grant(second))
            self.assertEqual(gpu.status()['holder']['loan'], first)
            gpu.idle(first, on=False)
            self.assertTrue(gpu.should_yield(second))
            gpu.release(second)
            self.assertTrue(gpu.try_grant(first))

    def test_expiring_loan_survives_departed_acquire_client_without_extending_expiry(self):
        for cls in ('batch','factory'):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as root:
                clock = [100]
                gpu = lease.Gpu(root, clock=lambda: clock[0], alive=lambda pid,start: clock[0]==100)
                first = gpu.request('remote', pid=17, ttl=20)
                self.assertTrue(gpu.try_grant(first))
                gpu.idle(first)
                clock[0] += 6
                second = gpu.request('second', cls=cls, ttl=30)
                self.assertTrue(gpu.try_grant(second))
                self.assertTrue(gpu.waiting(first))
                clock[0] = 121
                self.assertFalse(gpu.known(first))
