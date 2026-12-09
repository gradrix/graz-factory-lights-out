import json
import os
import tempfile
import unittest
from pathlib import Path

from ops.apps import ship


def app(root, files=None):
    src = Path(root) / 'src'
    src.mkdir()
    for name, text in (files or {'index.html': '<!doctype html><title>t</title>', 'app.js': 'x()', 'style.css': 'a{}'}).items():
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return src


class ValidateTests(unittest.TestCase):
    def test_a_plain_static_app_passes(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(sorted(ship.validate('date', app(root))), ['app.js', 'index.html', 'style.css'])

    def test_unsafe_or_unexpected_content_is_refused(self):
        cases = {'missing index': {'app.js': 'x'}, 'server code': {'index.html': 'x', 'server.py': 'x'},
                 'hidden file': {'index.html': 'x', '.env': 'K=1'}, 'nested hidden': {'index.html': 'x', 'a/.git/config': 'x'}}
        for label, files in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as root, self.assertRaises(ship.ShipError):
                ship.validate('date', app(root, files))

    def test_symlinks_and_bad_names_are_refused(self):
        with tempfile.TemporaryDirectory() as root:
            src = app(root)
            os.symlink('/etc/passwd', src / 'passwd.txt')
            with self.assertRaises(ship.ShipError):
                ship.validate('date', src)
        for name in ('Date', 'a.b', '-x', 'x' * 40, 'api'):
            with self.subTest(name), tempfile.TemporaryDirectory() as root, self.assertRaises(ship.ShipError):
                ship.validate(name, app(root))

    def test_size_limit(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaises(ship.ShipError):
            ship.validate('date', app(root, {'index.html': 'x' * (ship.MAX_BYTES + 1)}))


class FakeRemote:
    """Stands in for docker, rsync and the e2e runs; records the order of effects."""
    def __init__(self, current=None, stage_ok=True, public_ok=(True,)):
        self.current, self.stage_ok, self.public_ok = current, stage_ok, list(public_ok)
        self.events = []

    def stage(self, src, tests):
        self.events.append('stage')
        return self.stage_ok, 'stage output'

    def read_current(self, host):
        return self.current

    def upload(self, host, release, src):
        self.events.append(('upload', release))

    def switch(self, host, release):
        self.events.append(('switch', release))
        self.current = release

    def public(self, host, tests):
        self.events.append('public')
        return self.public_ok.pop(0), 'public output'

    def smoke(self, host):
        self.events.append('smoke')
        return True

    def list_releases(self, host):
        return []


class ShipTests(unittest.TestCase):
    def ship(self, remote, stage_only=False):
        with tempfile.TemporaryDirectory() as root:
            src, tests = app(root), Path(root) / 'tests'
            tests.mkdir()
            (tests / 'test_app.py').write_text('def test_x(): pass\n')
            log = Path(root) / 'deploys.jsonl'
            try:
                return ship.ship('date', src, tests, remote, log, stage_only=stage_only, release='r2')
            finally:
                self.log = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def test_a_good_release_goes_live_after_both_test_runs(self):
        remote = FakeRemote(current='r1')
        result = self.ship(remote)
        self.assertEqual(remote.events, ['stage', ('upload', 'r2'), ('switch', 'r2'), 'public'])
        self.assertEqual(result['status'], 'live')
        self.assertEqual(result['url'], 'https://date.apps.lmgx.site/')
        self.assertEqual(self.log[0]['previous'], 'r1')

    def test_a_stage_failure_never_reaches_production(self):
        remote = FakeRemote(current='r1', stage_ok=False)
        with self.assertRaises(ship.ShipError):
            self.ship(remote)
        self.assertEqual(remote.events, ['stage'])
        self.assertEqual(self.log[0]['status'], 'stage_failed')

    def test_a_public_failure_rolls_back_to_the_previous_release(self):
        remote = FakeRemote(current='r1', public_ok=(False,))
        with self.assertRaises(ship.ShipError):
            self.ship(remote)
        self.assertEqual(remote.events, ['stage', ('upload', 'r2'), ('switch', 'r2'), 'public', ('switch', 'r1'), 'smoke'])
        self.assertEqual(remote.current, 'r1')
        self.assertEqual(self.log[0]['status'], 'rolled_back')
        self.assertTrue(self.log[0]['previous_healthy'])

    def test_a_failed_first_release_is_taken_offline(self):
        remote = FakeRemote(current=None, public_ok=(False,))
        with self.assertRaises(ship.ShipError):
            self.ship(remote)
        self.assertEqual(remote.events[-1], ('switch', None))
        self.assertIsNone(remote.current)

    def test_stage_only_stops_before_production(self):
        remote = FakeRemote(current='r1')
        self.assertEqual(self.ship(remote, stage_only=True)['status'], 'staged')
        self.assertEqual(remote.events, ['stage'])


class FailureTests(unittest.TestCase):
    def test_a_hung_command_is_a_failure_not_an_exception(self):
        code, out = ship.run(['sleep', '5'], timeout=1)
        self.assertEqual(code, 124)
        self.assertIn('timed out', out)

    def test_upload_and_rollback_failures_are_logged(self):
        class Broken(FakeRemote):
            def upload(self, host, release, src):
                raise ship.ShipError('upload refused')
        with tempfile.TemporaryDirectory() as root:
            src, log = app(root), Path(root) / 'log.jsonl'
            with self.assertRaises(ship.ShipError):
                ship.ship('date', src, src, Broken(current='r1'), log, release='r2')
            self.assertEqual(json.loads(log.read_text())['status'], 'deploy_failed')

        class NoRollback(FakeRemote):
            def switch(self, host, release):
                if release == 'r1':
                    raise ship.ShipError('link refused')
                super().switch(host, release)
        with tempfile.TemporaryDirectory() as root:
            src, log = app(root), Path(root) / 'log.jsonl'
            with self.assertRaisesRegex(ship.ShipError, 'ROLLBACK FAILED'):
                ship.ship('date', src, src, NoRollback(current='r1', public_ok=(False,)), log, release='r2')
            self.assertEqual(json.loads(log.read_text())['status'], 'rollback_failed')




class PruneTests(unittest.TestCase):
    def test_keeps_the_newest_releases_and_always_live_and_previous(self):
        releases = ['20261201T000000Z', '20261202T000000Z', '20261203T000000Z', '20261204T000000Z', '20261205T000000Z']
        self.assertEqual(ship.stale_releases(releases, live='20261205T000000Z', previous='20261201T000000Z', keep=2),
                         ['20261202T000000Z', '20261203T000000Z'])
        self.assertEqual(ship.stale_releases(releases[:2], live=releases[1], previous=releases[0], keep=3), [])

    def test_a_live_release_prunes_and_a_prune_failure_does_not_undo_it(self):
        class Pruning(FakeRemote):
            def list_releases(self, host):
                return ['r0', 'r1', 'r2']

            def prune(self, host, stale):
                self.events.append(('prune', stale))
        remote = Pruning(current='r1')
        with tempfile.TemporaryDirectory() as root:
            src, log = app(root), Path(root) / 'log.jsonl'
            result = ship.ship('date', src, src, remote, log, release='r2', keep=2)
        self.assertEqual(remote.events[-1], ('prune', ['r0']))
        self.assertEqual(result['pruned'], ['r0'])

        class Broken(Pruning):
            def prune(self, host, stale):
                raise ship.ShipError('delete refused')
        with tempfile.TemporaryDirectory() as root:
            src, log = app(root), Path(root) / 'log.jsonl'
            result = ship.ship('date', src, src, Broken(current='r1'), log, release='r2', keep=2)
        self.assertEqual(result['status'], 'live')
        self.assertIn('delete refused', result['prune_error'])

    def test_a_rolled_back_release_prunes_nothing(self):
        class Pruning(FakeRemote):
            def list_releases(self, host):
                raise AssertionError('must not prune after a failure')
        with tempfile.TemporaryDirectory() as root:
            src, log = app(root), Path(root) / 'log.jsonl'
            with self.assertRaises(ship.ShipError):
                ship.ship('date', src, src, Pruning(current='r1', public_ok=(False,)), log, release='r2', keep=2)


class HungContainerTests(unittest.TestCase):
    def test_a_timed_out_test_run_removes_its_container(self):
        calls = []

        def fake_run(command, timeout=600):
            calls.append(command)
            return (124, 'timed out') if command[:2] == ['docker', 'run'] else (0, '')
        real, ship.run = ship.run, fake_run
        try:
            ok, _ = ship.DockerRemote().e2e('/tmp', 'http://stage:8080')
        finally:
            ship.run = real
        self.assertFalse(ok)
        name = calls[0][calls[0].index('--name') + 1]
        self.assertIn(['docker', 'rm', '-f', name], calls)


class StageConfigTests(unittest.TestCase):
    def test_stage_serves_the_same_content_policy_as_production(self):
        policy = ship.CONTENT_POLICY
        self.assertIn(policy, ship.stage_caddyfile())
        self.assertIn("script-src 'self'", policy)
        for header in ('Strict-Transport-Security', 'Permissions-Policy', 'X-Content-Type-Options', 'Referrer-Policy'):
            self.assertIn(header, ship.stage_caddyfile())  # same headers as production (home-lab Caddyfile.j2)
        self.assertNotIn('unsafe-eval', policy)


if __name__ == '__main__':
    unittest.main()
