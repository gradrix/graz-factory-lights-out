"""Deploying a factory-built service (ops/apps/serve.py, product decision 007): build, stage, switch, check, roll back."""
import subprocess
import sys
import json
import tempfile
import time
import urllib.request
import unittest
from unittest import mock
from pathlib import Path

from ops.apps import serve

SPEC = {'command': ['python', '-m', 'app'], 'port': 8000, 'health': '/health', 'env': {'APP_MODE': 'demo'},
        'smoke': {'path': '/', 'status': 200, 'contains': 'demo'}}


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


class ManifestSpec(unittest.TestCase):
    def test_the_example_planners_are_given_passes_the_deploy_check(self):
        # the factory planner's description of deploy.json (serve.MANIFEST_SPEC) carries this example: it must stay valid
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'deploy.json').write_text(json.dumps(serve.MANIFEST_EXAMPLE))
            self.assertEqual(serve.manifest(d, 'countdown')['port'], 8000)
        for field in ('command', 'port', 'health', 'smoke', '0.0.0.0'):
            self.assertIn(field, serve.MANIFEST_SPEC)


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
        self.deploy(FakeDocker(), release='r0')
        docker = FakeDocker(live='gflo-svc-control:r0', checks=(False, True))
        with self.assertRaisesRegex(serve.ServeError, 'rolled back to gflo-svc-control:r0'):
            self.deploy(docker)
        self.assertEqual(docker.events[-3:], [('check', 'gflo-svc-control:r1'), ('switch', 'gflo-svc-control:r0', 18100),
                                              ('check', 'gflo-svc-control:r0')])
        self.assertEqual(self.log(), ['live', 'rolled_back'])
        self.assertEqual(json.loads((self.root / 'state' / 'services.json').read_text())['control']['image'], 'gflo-svc-control:r0')
        first = FakeDocker(checks=(False,))
        with self.assertRaisesRegex(serve.ServeError, 'rolled back to stopped'):
            self.deploy(first, name='fresh')
        self.assertEqual(first.events[-1], ('switch', None, 18101))  # no previous: the service is stopped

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

    def test_a_replacement_start_exception_restores_the_previous_release(self):
        self.deploy(FakeDocker(), release='r0')

        class StartFails(FakeDocker):
            def switch(self, name, image, spec, port):
                self.events.append(('switch', image, port))
                self.live = None
                if image.endswith(':r1'):
                    raise serve.ServeError('injected start failure')
                self.live = image

        docker = StartFails(live='gflo-svc-control:r0')
        with self.assertRaisesRegex(serve.ServeError, 'rolled back'):
            self.deploy(docker)
        self.assertEqual(docker.live, 'gflo-svc-control:r0')
        self.assertEqual(self.log()[-1], 'rolled_back')

    def test_a_check_exception_restores_and_an_unhealthy_restore_is_a_failed_rollback(self):
        self.deploy(FakeDocker(), release='r0')
        docker = FakeDocker(live='gflo-svc-control:r0')
        docker.check = mock.Mock(side_effect=[OSError('probe failed'), (False, 'old unhealthy')])
        with self.assertRaisesRegex(serve.ServeError, 'ROLLBACK FAILED'):
            self.deploy(docker)
        self.assertEqual(docker.events[-1], ('switch', 'gflo-svc-control:r0', 18100))
        self.assertEqual(self.log()[-1], 'rollback_failed')

    def test_readiness_and_user_operation_are_both_checked(self):
        docker = serve.Docker()
        with mock.patch.object(docker, 'probe', side_effect=[(True, 'ready'), (False, 'operation failed')]) as probe:
            self.assertFalse(docker.check('control', SPEC, 18100)[0])
            self.assertEqual(probe.call_count, 2)

    def test_a_service_must_declare_a_successful_user_operation(self):
        for smoke in (None, {}, {'path': '/', 'status': 403, 'contains': 'x'},
                      {'path': '/', 'status': 200, 'contains': ''}):
            (self.src / 'deploy.json').write_text(json.dumps(dict(SPEC, smoke=smoke)))
            with self.subTest(smoke=smoke), self.assertRaisesRegex(serve.ServeError, 'smoke'):
                self.deploy(FakeDocker())

    def test_only_owner_runtime_grants_reach_production_and_cannot_be_overridden(self):
        policy = {'network': 'gflo-test', 'env_file': '/owner/private.env', 'protected_env': ['API_TOKEN'], 'mounts': []}
        spec = dict(SPEC, runtime={'env_file': '/untrusted.env'})
        (self.src / 'deploy.json').write_text(json.dumps(spec))
        self.assertNotIn('runtime', serve.manifest(self.src, 'control'))
        seen = []

        class Capture(FakeDocker):
            def stage(self, name, image, spec):
                seen.append(spec.get('runtime'))
                return super().stage(name, image, spec)

        serve.deploy('control', self.src, Capture(), state=self.root / 'state', runtime=policy)
        self.assertEqual(seen, [policy])  # adapter's stage never passes runtime arguments to Docker
        retained = json.loads((self.root / 'state' / 'services.json').read_text())['control']['spec']
        self.assertEqual(retained['runtime'], policy)
        self.assertNotIn('runtime', SPEC)
        (self.src / 'deploy.json').write_text(json.dumps(dict(SPEC, env={'APP_MODE': 'override'})))
        with self.assertRaisesRegex(serve.ServeError, 'cannot override'):
            serve.deploy('other', self.src, FakeDocker(), state=self.root / 'other',
                         runtime=dict(policy, protected_env=['APP_MODE']))

    def test_http_probe_requires_exact_success_and_the_operation_response(self):
        import http.server
        import subprocess
        import sys
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(int(self.path[1:]))
                self.end_headers()
                self.wfile.write(b'demo ready')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def transport(command, **kwargs):
            p = subprocess.run([sys.executable, *command[-2:]], capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr

        with mock.patch.object(serve, 'run', side_effect=transport), mock.patch.object(serve.time, 'sleep'):
            for code in (200, 302, 403, 404, 500):
                url = f'http://127.0.0.1:{server.server_port}/{code}'
                self.assertEqual(serve.Docker().probe(url, 'control', tries=1)[0], code == 200)
            url = f'http://127.0.0.1:{server.server_port}/200'
            self.assertTrue(serve.Docker().probe(url, 'control', tries=1, contains='demo')[0])
            self.assertFalse(serve.Docker().probe(url, 'control', tries=1, contains='not present')[0])

    def test_an_app_on_an_isolated_runtime_network_is_reached_through_its_door(self):
        commands = []
        with mock.patch.object(serve, 'run', side_effect=lambda c, **k: commands.append(c) or (0, '')):
            serve.Docker().switch('control', 'img:1', dict(SPEC, port=8000, runtime={'network': 'gflo-control-runtime'}), 18101)
        app = next(c for c in commands if c[:2] == ['docker', 'run'] and 'img:1' in c)
        door = next(c for c in commands if c[:2] == ['docker', 'run'] and 'gflo-svc-control-door' in c)
        self.assertNotIn('-p', app)  # Docker publishes nothing from an --internal network: the door does
        self.assertEqual(app[app.index('--network') + 1], 'gflo-control-runtime')
        self.assertEqual(door[door.index('-p') + 1], f'{serve.MESH_IP}:18101:{serve.DOOR_PORT}')
        self.assertEqual(door[-3:], ['gflo-svc-control', '8000', str(serve.DOOR_PORT)])
        self.assertIn(['docker', 'network', 'connect', 'gflo-control-runtime', 'gflo-svc-control-door'], commands)
        self.assertEqual(commands[0], ['docker', 'rm', '-f', 'gflo-svc-control', 'gflo-svc-control-door'])
        commands.clear()
        with mock.patch.object(serve, 'run', side_effect=lambda c, **k: commands.append(c) or (0, '')):
            serve.Docker().switch('plain', 'img:2', dict(SPEC, port=8000), 18102)
        self.assertEqual(sum(c[:2] == ['docker', 'run'] for c in commands), 1)  # no runtime network: published directly
        self.assertIn(f'{serve.MESH_IP}:18102:8000', commands[-1])

    def test_the_door_forwards_http_to_the_app(self):
        import http.server
        import socket
        import threading

        class Hello(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = self.headers.get('Host', '').encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        app = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Hello)
        threading.Thread(target=app.serve_forever, daemon=True).start()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            listen = probe.getsockname()[1]
        door = subprocess.Popen([sys.executable, '-c', serve.DOOR, '127.0.0.1', str(app.server_address[1]), str(listen)])
        try:
            for _ in range(50):
                try:
                    request = urllib.request.Request(f'http://127.0.0.1:{listen}/health', headers={'Host': 'control.example'})
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertEqual((response.status, response.read()), (200, b'control.example'))
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                self.fail('the door never answered')
        finally:
            door.kill()
            door.wait()
            app.shutdown()

    def test_production_limits_and_mesh_only_publishing(self):
        args = serve.LIMITS
        for flag in ('--read-only', '--cap-drop', 'no-new-privileges', '--pids-limit', '65534:65534'):
            self.assertIn(flag, args)
        self.assertIn('USER 65534:65534', serve.DOCKERFILE)


if __name__ == '__main__':
    unittest.main()
