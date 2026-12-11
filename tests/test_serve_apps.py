"""Deploying a factory-built service (ops/apps/serve.py, product decision 007): build, stage, switch, check, roll back."""
import json
import tempfile
import unittest
from pathlib import Path

from ops.apps import serve

SPEC = {'command': ['python', '-m', 'app'], 'port': 8000, 'health': '/health', 'env': {'APP_MODE': 'demo'}}


class FakeDocker:
    def __init__(self, live=None, stage_ok=True, checks=(True,)):
        self.live, self.stage_ok, self.checks, self.events = live, stage_ok, list(checks), []

    def build(self, src, image):
        self.events.append(('build', image))

    def stage(self, name, image, spec):
        self.events.append(('stage', image))
        return self.stage_ok, 'stage log'

    def live_image(self, name):
        return self.live

    def switch(self, name, image, spec, port):
        self.events.append(('switch', image, port))
        self.live = image

    def check(self, name, spec, port):
        self.events.append(('check', self.live))
        return self.checks.pop(0), 'check log'


class Serve(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.src = self.root / 'src'
        self.src.mkdir()
        (self.src / 'deploy.json').write_text(json.dumps(SPEC))

    def deploy(self, docker, release='r1', name='control'):
        return serve.deploy(name, self.src, docker, state=self.root / 'state', release=release)

    def log(self):
        return [json.loads(l)['status'] for l in (self.root / 'state' / 'services.jsonl').read_text().splitlines()]

    def test_a_healthy_service_goes_live_on_the_mesh_address_and_keeps_its_port(self):
        docker = FakeDocker()
        entry = self.deploy(docker)
        self.assertEqual(entry['status'], 'live')
        self.assertEqual(docker.events, [('build', 'gflo-svc-control:r1'), ('stage', 'gflo-svc-control:r1'),
                                         ('switch', 'gflo-svc-control:r1', 18100), ('check', 'gflo-svc-control:r1')])
        self.assertEqual(entry['url'], 'http://100.64.0.5:18100/')
        self.deploy(FakeDocker(live='gflo-svc-control:r1'), release='r2')
        other = self.deploy(FakeDocker(), name='recipes')
        services = json.loads((self.root / 'state' / 'services.json').read_text())
        self.assertEqual((services['control']['host_port'], services['control']['image'], other['host_port']),
                         (18100, 'gflo-svc-control:r2', 18101))

    def test_a_service_failing_on_staging_never_touches_the_live_one(self):
        docker = FakeDocker(live='gflo-svc-control:r0', stage_ok=False)
        with self.assertRaisesRegex(serve.ServeError, 'staging'):
            self.deploy(docker)
        self.assertFalse(any(e[0] == 'switch' for e in docker.events))
        self.assertEqual(self.log(), ['stage_failed'])

    def test_a_failed_check_after_the_switch_rolls_back_and_checks_the_old_one(self):
        docker = FakeDocker(live='gflo-svc-control:r0', checks=(False, True))
        with self.assertRaisesRegex(serve.ServeError, 'rolled back to gflo-svc-control:r0'):
            self.deploy(docker)
        self.assertEqual(docker.events[-3:], [('check', 'gflo-svc-control:r1'), ('switch', 'gflo-svc-control:r0', 18100),
                                              ('check', 'gflo-svc-control:r0')])
        self.assertEqual(self.log(), ['rolled_back'])
        self.assertFalse((self.root / 'state' / 'services.json').exists())  # nothing recorded as live
        first = FakeDocker(checks=(False,))
        with self.assertRaisesRegex(serve.ServeError, 'rolled back to stopped'):
            self.deploy(first, name='fresh')
        self.assertEqual(first.events[-1], ('switch', None, 18100))  # no previous: the service is stopped

    def test_the_manifest_is_checked_before_anything_runs(self):
        cases = {'no command': dict(SPEC, command=[]), 'low port': dict(SPEC, port=80),
                 'health url': dict(SPEC, health='http://x/'), 'secret': dict(SPEC, env={'FORGEJO_TOKEN': 'x'}),
                 'multiline': dict(SPEC, env={'A': 'x\ny'}), 'loopback env': dict(SPEC, env={'APP_BIND': '127.0.0.1'}),
                 'loopback arg': dict(SPEC, command=['uvicorn', 'app:app', '--host', 'localhost']),
                 'loopback flag': dict(SPEC, command=['app', '--bind=127.0.0.1:8000'])}
        for label, spec in cases.items():
            with self.subTest(label):
                (self.src / 'deploy.json').write_text(json.dumps(spec))
                docker = FakeDocker()
                with self.assertRaises(serve.ServeError):
                    self.deploy(docker)
                self.assertEqual(docker.events, [])
        (self.src / 'deploy.json').write_text(json.dumps(dict(SPEC, env={'APP_BIND': '127.0.0.1'})))
        with self.assertRaisesRegex(serve.ServeError, 'must listen on 0.0.0.0'):
            self.deploy(FakeDocker())
        (self.src / 'deploy.json').write_text(json.dumps(dict(SPEC, env={'APP_HOST': 'control.example.org', 'APP_BIND': '0.0.0.0'})))
        self.deploy(FakeDocker())  # a public host name and 0.0.0.0 are fine
        (self.src / 'deploy.json').write_text(json.dumps(SPEC))
        for name in ('git', 'Control', 'a_b'):
            with self.subTest(name), self.assertRaises(serve.ServeError):
                self.deploy(FakeDocker(), name=name)
        (self.src / 'deploy.json').unlink()
        with self.assertRaisesRegex(serve.ServeError, 'no deploy.json'):
            self.deploy(FakeDocker())

    def test_production_limits_and_mesh_only_publishing(self):
        args = serve.LIMITS
        for flag in ('--read-only', '--cap-drop', 'no-new-privileges', '--pids-limit', '65534:65534'):
            self.assertIn(flag, args)
        self.assertIn('USER 65534:65534', serve.DOCKERFILE)


if __name__ == '__main__':
    unittest.main()
