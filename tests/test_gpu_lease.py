"""GPU lease (ops/gpu/lease.py): one holder, strict classes first, nested grants, reaping, checkpoints at safe points."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'gpu'))

import lease  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.dead = set()
        self.hooks = []
        self.started = {}  # pid -> start time of the process now using that pid
        self.fail_hook = False
        self.gpu = lease.Gpu(Path(self.tmp.name), clock=self.clock, hook=self.hook, starts=lambda pid: self.started.get(pid, 1),
                             alive=lambda pid, start=None: pid not in self.dead and start == self.started.get(pid, 1))

    def hook(self, kind):
        self.hooks.append(kind)
        if self.fail_hook:
            raise RuntimeError('router did not unload')

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, name, cls='batch', **kw):
        kw.setdefault('pid', 100 + len(name))
        return self.gpu.request(name, cls, **kw)

    def tick(self, s=1):
        self.clock.t += s


class Order(Base):
    def test_a_free_gpu_is_granted_at_once(self):
        a = self.ask('bench')
        self.assertTrue(self.gpu.try_grant(a))
        self.assertEqual(self.gpu.status()['holder']['name'], 'bench')

    def test_a_second_request_waits_while_the_first_holds(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        b = self.ask('factory-q', 'factory')
        self.assertFalse(self.gpu.try_grant(b))

    def test_after_release_the_strictest_class_goes_first_not_the_oldest(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        b = self.ask('bench-2')
        self.tick()
        c = self.ask('image', 'interactive')
        self.tick()
        d = self.ask('factory-q', 'factory')
        self.gpu.release(a)
        self.assertFalse(self.gpu.try_grant(b))
        self.assertFalse(self.gpu.try_grant(d))
        self.assertTrue(self.gpu.try_grant(c))
        self.gpu.release(c)
        self.assertFalse(self.gpu.try_grant(b))
        self.assertTrue(self.gpu.try_grant(d))

    def test_within_a_class_first_come_first_served(self):
        a = self.ask('hold', 'interactive')
        self.gpu.try_grant(a)
        b = self.ask('b1')
        self.tick()
        c = self.ask('b2')
        self.gpu.release(a)
        self.assertFalse(self.gpu.try_grant(c))
        self.assertTrue(self.gpu.try_grant(b))

    def test_an_unknown_class_is_refused(self):
        with self.assertRaises(ValueError):
            self.ask('x', 'urgent')

    def test_release_of_an_unknown_id_changes_nothing(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.gpu.release('nope')
        self.assertEqual(self.gpu.status()['holder']['id'], a)


class Yielding(Base):
    def test_with_only_batch_waiting_the_holder_does_not_yield(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.ask('bench-2')
        self.assertFalse(self.gpu.should_yield(a))

    def test_a_stricter_waiter_makes_batch_yield(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.ask('factory-q', 'factory')
        self.assertTrue(self.gpu.should_yield(a))

    def test_the_holder_of_a_stricter_class_does_not_yield_to_a_lower_one(self):
        a = self.ask('factory-q', 'factory')
        self.gpu.try_grant(a)
        self.ask('bench')
        self.assertFalse(self.gpu.should_yield(a))

    def test_a_yielding_holder_keeps_its_place_ahead_of_later_batch(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.tick()
        later = self.ask('bench-later')
        f = self.ask('factory-q', 'factory')
        self.gpu.yield_turn(a)
        self.assertTrue(self.gpu.try_grant(f))
        self.gpu.release(f)
        self.assertFalse(self.gpu.try_grant(later))
        self.assertTrue(self.gpu.try_grant(a))

    def test_a_holder_with_nested_work_still_running_does_not_give_way(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        n = self.ask('step', parent=a)
        self.gpu.try_grant(n)
        self.ask('factory-q', 'factory')
        self.assertFalse(self.gpu.yield_turn(a))
        self.gpu.release(n)
        self.assertTrue(self.gpu.yield_turn(a))

    def test_yield_turn_without_a_stricter_waiter_keeps_the_lease(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.assertFalse(self.gpu.yield_turn(a))
        self.assertEqual(self.gpu.status()['holder']['id'], a)


class Nested(Base):
    def test_a_request_from_the_holders_tree_is_granted_at_once(self):
        a = self.ask('factory-run', 'factory')
        self.gpu.try_grant(a)
        self.ask('waiting-image', 'interactive')
        n = self.ask('image-step', 'factory', parent=a, kind='media')
        self.assertTrue(self.gpu.try_grant(n))
        self.assertEqual(self.hooks, ['llm', 'media'])

    def test_a_nested_lease_ends_with_its_parent(self):
        a = self.ask('factory-run', 'factory')
        self.gpu.try_grant(a)
        n = self.ask('image-step', 'factory', parent=a, kind='media')
        self.gpu.try_grant(n)
        self.gpu.release(a)
        self.assertIsNone(self.gpu.status()['holder'])
        self.assertFalse(self.gpu.try_grant(n))

    def test_a_parent_that_is_not_the_holder_gives_no_shortcut(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        n = self.ask('x', 'factory', parent='someone-else')
        self.assertFalse(self.gpu.try_grant(n))

    def test_a_nested_request_cannot_raise_its_class(self):
        a = self.ask('factory-run', 'factory')
        self.gpu.try_grant(a)
        with self.assertRaises(ValueError):
            self.ask('image-step', 'interactive', parent=a)


class Reaping(Base):
    def test_times_count_from_boot_and_a_reboot_starts_empty(self):
        self.ask('job')
        root = Path(self.tmp.name)
        state = json.loads((root / 'state.json').read_text())
        self.assertEqual(state['clock'], 'boottime')
        after = lease.Gpu(root, clock=self.clock, boot='another-boot', alive=lambda pid, start=None: True)
        self.assertEqual(after.status(), {'holder': None, 'waiting': []})
        self.assertIs(lease.Gpu(root).clock, lease.boot_clock)  # by default, not the wall clock

    def test_wall_clock_times_from_an_older_copy_become_boot_relative(self):
        root = Path(self.tmp.name)
        wall = time.time()
        (root / 'state.json').write_text(json.dumps({  # the old format, as a running older copy writes it
            'holder': {'id': 'h', 'name': 'run', 'cls': 'factory', 'kind': 'llm', 'pid': 1, 'pstart': 1, 'ttl': None,
                       'ts': wall - 100, 'seen': wall - 100, 'granted': wall - 60, 'nested': []},
            'waiting': [{'id': 'w', 'name': 'image', 'cls': 'interactive', 'kind': 'media', 'pid': 2, 'pstart': 1,
                         'ttl': 30, 'ts': wall - 5, 'seen': wall - 5, 'nested': [], 'parent': None}]}))
        gpu = lease.Gpu(root, clock=self.clock, boot='b', alive=lambda pid, start=None: True)
        state = gpu.status()
        self.assertAlmostEqual(state['holder']['granted'], self.clock() - 60, delta=2)
        self.assertAlmostEqual(state['waiting'][0]['seen'], self.clock() - 5, delta=2)
        self.assertTrue(gpu.should_yield('h'))  # the stricter waiter is seen, with times that make sense
        self.assertGreater(lease.boot_clock(), 0)

    def test_a_dead_local_holder_loses_the_lease(self):
        a = self.ask('bench', pid=4242)
        self.gpu.try_grant(a)
        b = self.ask('factory-q', 'factory')
        self.dead.add(4242)
        self.assertTrue(self.gpu.try_grant(b))

    def test_a_remote_holder_that_stops_renewing_loses_the_lease(self):
        a = self.ask('factory-q', 'factory', pid=None, ttl=60)
        self.gpu.try_grant(a)
        b = self.ask('bench')
        self.tick(30)
        self.gpu.renew(a)
        self.tick(50)
        self.assertFalse(self.gpu.try_grant(b))
        self.tick(20)
        self.assertTrue(self.gpu.try_grant(b))

    def test_a_remote_request_needs_a_ttl(self):
        with self.assertRaises(ValueError):
            self.ask('remote', 'factory', pid=None)

    def test_an_abandoned_waiter_does_not_block_the_queue(self):
        a = self.ask('hold', 'interactive')
        self.gpu.try_grant(a)
        gone = self.ask('gone', 'factory', pid=5151)
        b = self.ask('bench')
        self.gpu.release(a)
        self.dead.add(5151)
        self.assertTrue(self.gpu.try_grant(b))
        self.assertNotIn(gone, [w['id'] for w in self.gpu.status()['waiting']])

    def test_renewing_an_expired_lease_fails(self):
        a = self.ask('r', 'factory', pid=None, ttl=10)
        self.gpu.try_grant(a)
        self.tick(11)
        self.gpu.status()
        self.assertFalse(self.gpu.renew(a))


class ReviewFindings(Base):
    """Defects the independent review of 28a reproduced (2026-12-11); each failed before the fix."""

    def test_a_nested_job_that_died_is_reaped_so_the_holder_can_give_way_again(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        n = self.ask('step', pid=7777, parent=a)
        self.gpu.try_grant(n)
        self.ask('factory-q', 'factory')
        self.assertFalse(self.gpu.yield_turn(a))
        self.dead.add(7777)
        self.assertTrue(self.gpu.yield_turn(a))

    def test_a_remote_holder_giving_way_keeps_its_place_while_its_waiter_lives(self):
        a = self.ask('remote-bench', pid=None, ttl=60)
        self.gpu.try_grant(a)
        self.tick()
        later = self.ask('bench-later')
        f = self.ask('factory-q', 'factory')
        self.assertTrue(self.gpu.yield_turn(a, waiter_pid=6060))
        self.tick(600)  # far past the ttl: the waiting process, not the ttl, keeps it in line
        self.assertTrue(self.gpu.try_grant(f))
        self.gpu.release(f)
        self.assertFalse(self.gpu.try_grant(later))
        self.assertTrue(self.gpu.try_grant(a))
        self.assertTrue(self.gpu.renew(a))

    def test_a_nested_remote_lease_can_renew_and_expires_when_it_stops(self):
        a = self.ask('factory-run', 'factory')
        self.gpu.try_grant(a)
        n = self.ask('image-step', 'factory', pid=None, ttl=30, parent=a, kind='media')
        self.gpu.try_grant(n)
        self.tick(20)
        self.assertTrue(self.gpu.renew(n))
        self.tick(20)
        self.assertEqual([x['id'] for x in self.gpu.status()['holder']['nested']], [n])
        self.tick(20)
        self.assertEqual(self.gpu.status()['holder']['nested'], [])

    def test_a_failing_hook_keeps_the_grant_and_says_so(self):
        a = self.ask('image', 'interactive', kind='media')
        self.fail_hook = True
        with self.assertRaises(lease.HookFailed):
            self.gpu.try_grant(a)
        self.assertEqual(self.gpu.status()['holder']['id'], a)

    def test_a_reused_pid_does_not_keep_a_dead_holder(self):
        a = self.ask('bench', pid=4343)
        self.gpu.try_grant(a)
        b = self.ask('factory-q', 'factory')
        self.started[4343] = 2  # the holder exited and another process got its pid
        self.assertTrue(self.gpu.try_grant(b))

    def test_the_class_cap_holds_while_the_parent_waits_after_giving_way(self):
        a = self.ask('bench')
        self.gpu.try_grant(a)
        self.ask('factory-q', 'factory')
        self.gpu.yield_turn(a)
        with self.assertRaises(ValueError):
            self.ask('step', 'interactive', parent=a)


class Cli(unittest.TestCase):
    """End to end through the command: run holds the lease for the child and releases it after."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, GPU_LEASE_DIR=self.tmp.name, GPU_LEASE_HOOK='', GPU_LEASE_POLL='0.05')
        self.env.pop('GPU_LEASE_ID', None)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, str(ROOT / 'ops' / 'gpu' / 'lease.py'), *args], capture_output=True,
                              text=True, env=env or self.env, timeout=30)

    def test_run_exports_the_lease_and_returns_the_childs_exit_code(self):
        r = self.cli('run', '--name', 'child', '--class', 'factory', '--', sys.executable, '-c',
                     'import os,sys; print(os.environ["GPU_LEASE_ID"]); sys.exit(3)')
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertTrue(r.stdout.strip())
        self.assertIn('"holder": null', self.cli('status').stdout)

    def test_run_tells_its_job_the_lease_name_class_and_kind_for_asking_again(self):
        r = self.cli('run', '--name', 'change:x', '--class', 'factory', '--kind', 'llm', '--', sys.executable, '-c',
                     'import os; print(os.environ["GPU_LEASE_NAME"], os.environ["GPU_LEASE_CLASS"], os.environ["GPU_LEASE_KIND"])')
        self.assertEqual(r.stdout.split(), ['change:x', 'factory', 'llm'])

    def test_acquire_hold_pid_is_held_while_that_process_lives(self):
        service = subprocess.Popen(['sleep', '60'])
        try:
            r = self.cli('acquire', '--name', 'image', '--class', 'interactive', '--kind', 'media', '--hold-pid', str(service.pid))
            self.assertEqual(r.returncode, 0, r.stderr)
            holder = json.loads(self.cli('status').stdout)['holder']
            self.assertEqual((holder['id'], holder['pid'], holder['ttl']), (r.stdout.strip(), service.pid, None))
        finally:
            service.kill()
            service.wait()
        self.assertIsNone(json.loads(self.cli('status').stdout)['holder'])  # gone with its process
        self.assertNotEqual(self.cli('acquire', '--name', 'x', '--hold-pid', '999999').returncode, 0)

    def test_nested_run_inside_run_does_not_deadlock(self):
        inner = f'{sys.executable} {ROOT / "ops" / "gpu" / "lease.py"} run --name inner --class batch -- true'
        r = self.cli('run', '--name', 'outer', '--class', 'batch', '--', 'sh', '-c', inner)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_checkpoint_outside_a_lease_is_a_no_op(self):
        self.assertEqual(self.cli('checkpoint').returncode, 0)

    def test_acquire_prints_an_id_that_release_accepts(self):
        r = self.cli('acquire', '--name', 'remote', '--class', 'factory', '--ttl', '60')
        self.assertEqual(r.returncode, 0, r.stderr)
        lid = r.stdout.strip()
        self.assertIn(lid, self.cli('status').stdout)
        self.assertEqual(self.cli('release', lid).returncode, 0)
        self.assertIn('"holder": null', self.cli('status').stdout)

    def test_a_failing_hook_makes_run_give_the_lease_back_without_starting_the_child(self):
        env = dict(self.env, GPU_LEASE_HOOK='false')
        r = self.cli('run', '--name', 'x', '--', 'sh', '-c', 'echo STARTED', env=env)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn('STARTED', r.stdout)
        self.assertIn('"holder": null', self.cli('status').stdout)

    def test_a_child_killed_by_a_signal_gives_the_shell_exit_code(self):
        r = self.cli('run', '--name', 'x', '--', 'sh', '-c', 'kill -TERM $$')
        self.assertEqual(r.returncode, 143)

    def test_run_takes_its_turn_back_when_the_waiting_checkpoint_dies(self):
        lease_py = ROOT / 'ops' / 'gpu' / 'lease.py'
        child = (f'import os,subprocess,sys,time,json\n'
                 f'd=os.environ["GPU_LEASE_DIR"]; me=os.environ["GPU_LEASE_ID"]\n'
                 f'while not os.path.exists(d+"/factory-waits"): time.sleep(0.05)\n'
                 f'cp=subprocess.Popen([sys.executable,"{lease_py}","checkpoint"])\n'
                 f'time.sleep(1); cp.kill(); cp.wait(); open(d+"/killed","w").close()\n'
                 f'for _ in range(200):\n'
                 f'    s=json.loads(subprocess.run([sys.executable,"{lease_py}","status"],capture_output=True,text=True).stdout)\n'
                 f'    if s["holder"] and s["holder"]["id"]==me: print("REGAINED"); sys.exit(0)\n'
                 f'    time.sleep(0.05)\n'
                 f'sys.exit(9)\n')
        run = subprocess.Popen([sys.executable, str(lease_py), 'run', '--name', 'bench', '--', sys.executable, '-c',
                                child], env=self.env, stdout=subprocess.PIPE, text=True)
        gpu = lease.Gpu(Path(self.tmp.name))
        for _ in range(200):
            if gpu.status()['holder']:
                break
            time.sleep(0.05)
        f = gpu.request('factory-q', 'factory', pid=os.getpid())
        Path(self.tmp.name, 'factory-waits').touch()
        gpu.wait(f, 0.05)
        for _ in range(200):
            if Path(self.tmp.name, 'killed').exists():
                break
            time.sleep(0.05)
        gpu.release(f)
        out, _ = run.communicate(timeout=30)
        self.assertEqual(run.returncode, 0)
        self.assertIn('REGAINED', out)


class QueueUnderLease(unittest.TestCase):
    """The rig queue runs each job under a batch lease when gpu-lease is installed; queue_lib checkpoints between models."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.bin = t / 'gpu-lease'
        self.bin.write_text(f'#!/bin/sh\nexec {sys.executable} {ROOT / "ops" / "gpu" / "lease.py"} "$@"\n')
        self.bin.chmod(0o755)
        self.env = dict(os.environ, GPU_LEASE_DIR=str(t / 'lease'), GPU_LEASE_BIN=str(self.bin), GPU_LEASE_POLL='0.05',
                        GFLO_QUEUE=str(t / 'q'), HOME=str(t))
        self.env.pop('GPU_LEASE_ID', None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_job_runs_holding_a_batch_lease_and_releases_it(self):
        q = Path(self.env['GFLO_QUEUE'])
        (q / 'jobs').mkdir(parents=True)
        (q / 'jobs' / '100-probe.sh').write_text(
            f'echo "$GPU_LEASE_ID" > {q}/id\n{self.bin} status > {q}/during\ntouch {q}/STOP\n')
        subprocess.run(['bash', str(ROOT / 'ops' / 'rig_queue.sh')], env=self.env, timeout=60, check=True)
        during = json.loads((q / 'during').read_text())
        self.assertEqual(during['holder']['name'], 'queue:100-probe')
        self.assertEqual(during['holder']['cls'], 'batch')
        self.assertEqual(during['holder']['id'], (q / 'id').read_text().strip())
        self.assertTrue((q / 'done' / '100-probe.sh').exists())
        after = subprocess.run([str(self.bin), 'status'], env=self.env, capture_output=True, text=True).stdout
        self.assertIsNone(json.loads(after)['holder'])

    def test_wait_yield_gives_way_to_a_stricter_request_between_models(self):
        gpu = lease.Gpu(Path(self.env['GPU_LEASE_DIR']))
        bench = gpu.request('bench', 'batch', pid=os.getpid())
        gpu.try_grant(bench)
        factory = gpu.request('factory-q', 'factory', pid=os.getpid())
        script = (f'source {ROOT / "ops" / "benchmark" / "queue_lib.sh"}; wait_yield; '
                  f'{self.bin} status')
        child = subprocess.Popen(['bash', '-c', script], env=dict(self.env, GPU_LEASE_ID=bench),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while not gpu.try_grant(factory) and time.time() < deadline:  # granted only if wait_yield gave way
            time.sleep(0.05)
        self.assertEqual(gpu.status()['holder']['id'], factory)
        gpu.release(factory)
        out, err = child.communicate(timeout=30)
        self.assertIn('giving way', err)
        self.assertEqual(json.loads(out)['holder']['id'], bench)


class IssueLoopBusy(unittest.TestCase):
    """ops/controller/issues.sh gpu_busy: a lease holder waits for the handover; a job in the rig metrics with no lease
    holder (hand-started gate, an old queue) still makes the loop skip as before (independent review of 28b)."""

    def busy(self, leased, status, prom):
        source = (ROOT / 'ops' / 'controller' / 'issues.sh').read_text()
        start = source.index('gpu_busy() {')
        function = source[start:source.index('\n}\n', start) + 3]
        with tempfile.TemporaryDirectory() as tmp:
            jq = Path(tmp) / 'jq'  # the test image has no jq: this answers the one query gpu_busy makes
            jq.write_text(f'#!{sys.executable}\nimport json,sys\nh=json.load(sys.stdin)["holder"]\nprint(h["name"] if h else "")\n')
            jq.chmod(0o755)
            script = (f'set -euo pipefail\nLEASED={leased}\nLEASE=/x/gpu-lease\n'
                      f'rig() {{ case "$*" in *status*) echo {shlex.quote(status)};; *gflo.prom*) printf %s {shlex.quote(prom)};; esac; }}\n'
                      f'{function}\nbusy=$(gpu_busy || true)\necho "[$busy]"\n')
            out = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30,
                                 env=dict(os.environ, PATH=f'{tmp}:{os.environ["PATH"]}'))
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_a_lease_holder_is_reported_as_a_lease(self):
        self.assertEqual(self.busy(1, '{"holder": {"name": "queue:150-x"}}', 'gflo_job{kind="rolebench"} 1'),
                         '[lease queue:150-x]')

    def test_a_job_without_a_lease_holder_is_reported_as_unleased(self):
        self.assertEqual(self.busy(1, '{"holder": null}', 'gflo_job{kind="gflo"} 1'), '[unleased gflo_job{kind="gflo"} 1]')

    def test_without_gpu_lease_the_metrics_decide_as_before(self):
        self.assertEqual(self.busy('', '{"holder": {"name": "ignored"}}', 'gflo_job{kind="harbor"} 1'),
                         '[unleased gflo_job{kind="harbor"} 1]')

    def test_an_idle_rig_is_not_busy(self):
        self.assertEqual(self.busy(1, '{"holder": null}', ''), '[]')

    def test_run_gives_up_after_wait_max_and_withdraws_its_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            gpu = lease.Gpu(Path(tmp))
            gpu.try_grant(gpu.request('bench', 'batch', pid=os.getpid()))
            r = subprocess.run([sys.executable, str(ROOT / 'ops' / 'gpu' / 'lease.py'), 'run', '--name', 'q',
                                '--class', 'factory', '--wait-max', '0.3', '--', 'echo', 'RAN'], capture_output=True,
                               text=True, timeout=30, env=dict(os.environ, GPU_LEASE_DIR=tmp, GPU_LEASE_POLL='0.05'))
            self.assertEqual(r.returncode, 75)
            self.assertNotIn('RAN', r.stdout)
            self.assertEqual(gpu.status()['waiting'], [])


if __name__ == '__main__':
    unittest.main()


class Lending(Base):
    """Unit 31: an LLM holder idle past lend_after (waiting on a hosted model, running tests) lends the GPU to the first
    waiting LLM job and gets it back at the borrower's next safe point once its own safe point asks for it."""

    def setUp(self):
        super().setUp()
        self.gpu.lend_after = 120

    def factory_waiting_on_codex(self, kind='llm'):
        f = self.ask('change:a', 'factory', kind=kind, pid=301)
        self.assertTrue(self.gpu.try_grant(f))
        self.gpu.idle(f)
        return f

    def test_a_waiter_on_an_older_lease_version_does_not_block_a_loan(self):
        f = self.factory_waiting_on_codex()
        old = self.ask('queue:old-version', pid=306)
        with self.gpu._state() as state:  # written by a lease version before 2026-12-14: it never records asking
            next(w for w in state['waiting'] if w['id'] == old).pop('asked', None)
        b = self.ask('skills:trial', pid=302)
        self.tick(120)
        self.assertTrue(self.gpu.try_grant(b))
        self.assertEqual(self.gpu.status()['holder']['loan'], f)

    def test_of_two_polling_waiters_the_one_whose_turn_it_is_borrows(self):
        f = self.factory_waiting_on_codex()
        a = self.ask('queue:first', pid=307)
        b = self.ask('skills:second', pid=302)
        self.tick(120)
        self.assertTrue(self.gpu.try_grant(a))  # a polls and borrows: it is first
        self.assertFalse(self.gpu.try_grant(b))

    def test_a_first_waiter_that_polls_keeps_its_turn_for_the_loan(self):
        self.factory_waiting_on_codex()
        a = self.ask('queue:first', pid=307)
        b = self.ask('skills:second', pid=302)
        for _ in range(59):  # both poll every 2 s; b polls last, just after the delay
            self.tick(2)
            self.assertFalse(self.gpu.try_grant(a))
        self.tick(2)
        self.assertFalse(self.gpu.try_grant(b))  # a asked 2 s ago: the loan is a's
        self.assertTrue(self.gpu.try_grant(a))

    def test_a_waiter_silent_longer_than_the_ask_window_does_not_block_a_loan(self):
        self.factory_waiting_on_codex()
        self.ask('queue:stuck', pid=307)
        b = self.ask('skills:second', pid=302)
        self.tick(120)
        self.assertTrue(self.gpu.try_grant(b))

    def test_an_idle_holder_lends_after_the_delay_and_keeps_its_place_while_parked(self):
        f = self.factory_waiting_on_codex()
        b = self.ask('skills:trial', pid=302)
        self.tick(119)
        self.assertFalse(self.gpu.try_grant(b))
        self.tick(1)
        self.assertTrue(self.gpu.try_grant(b))
        self.assertEqual(self.gpu.status()['holder']['loan'], f)
        self.assertFalse(self.gpu.try_grant(f))  # its `run` polls: parked, it does not take the GPU back
        self.assertFalse(self.gpu.should_yield(b))

    def test_the_lenders_safe_point_makes_the_borrower_give_way_and_the_lender_goes_first(self):
        f = self.factory_waiting_on_codex()
        b = self.ask('skills:trial', pid=302)
        self.tick(120)
        self.gpu.try_grant(b)
        self.gpu.idle(f, on=False)  # the factory is back: its next model call wants the GPU
        self.assertTrue(self.gpu.should_yield(b))
        self.assertTrue(self.gpu.yield_turn(b, waiter_pid=302))
        self.assertTrue(self.gpu.try_grant(f))
        holder = self.gpu.status()['holder']
        self.assertEqual(holder['id'], f)
        self.assertNotIn('lent', holder)

    def test_an_idle_borrower_hands_back_at_once_when_the_lender_asks(self):
        f = self.factory_waiting_on_codex()
        b = self.ask('skills:trial', pid=302)
        self.tick(120)
        self.gpu.try_grant(b)
        self.gpu.idle(b)  # the borrower's agent runs a tool on the CPU
        self.gpu.idle(f, on=False)
        self.assertTrue(self.gpu.try_grant(f))
        self.assertFalse(self.gpu.try_grant(b))  # and the borrower waits at its next safe point

    def test_an_equal_class_lender_also_gets_its_gpu_back(self):
        a = self.ask('queue:job', pid=311)
        self.gpu.try_grant(a)
        self.gpu.idle(a)
        b = self.ask('skills:trial', pid=312)
        self.tick(120)
        self.assertTrue(self.gpu.try_grant(b))
        self.gpu.idle(a, on=False)
        self.assertTrue(self.gpu.should_yield(b))
        self.assertTrue(self.gpu.yield_turn(b, waiter_pid=312))
        self.assertTrue(self.gpu.try_grant(a))

    def test_no_loan_for_media_holders_nested_leases_or_when_turned_off(self):
        f = self.factory_waiting_on_codex(kind='media')
        b = self.ask('skills:trial', pid=302)
        self.tick(500)
        self.assertFalse(self.gpu.try_grant(b))
        self.gpu.release(f)
        self.gpu.try_grant(b)
        self.gpu.release(b)
        g = self.factory_waiting_on_codex()
        n = self.ask('change:a/step', 'factory', pid=303, parent=g)
        self.gpu.try_grant(n)
        c = self.ask('skills:other', pid=304)
        self.tick(500)
        self.assertFalse(self.gpu.try_grant(c))
        self.gpu.release(n)
        self.gpu.lend_after = 0
        self.assertFalse(self.gpu.try_grant(c))

    def test_the_lender_ending_leaves_the_borrower_holding_without_a_loan_to_answer(self):
        f = self.factory_waiting_on_codex()
        b = self.ask('skills:trial', pid=302)
        self.tick(120)
        self.gpu.try_grant(b)
        self.gpu.release(f)
        self.assertFalse(self.gpu.should_yield(b))

    def test_a_free_gpu_goes_past_a_parked_lender_to_the_next_job(self):
        f = self.factory_waiting_on_codex()
        b = self.ask('skills:trial', pid=302)
        self.tick(120)
        self.gpu.try_grant(b)
        self.gpu.release(b)  # the borrower is done; the factory still waits on Codex
        c = self.ask('skills:next', pid=305)
        self.assertFalse(self.gpu.try_grant(f))
        self.assertTrue(self.gpu.try_grant(c))
