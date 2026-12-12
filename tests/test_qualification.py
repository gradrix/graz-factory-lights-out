"""Qualification must establish its execution target before consuming model work."""
import json
import shutil
from pathlib import Path
import tempfile
import unittest

from docker_support import requires_docker
from unittest.mock import patch

from ops.qualify_coding import environment_check, main
from gflo.sandbox import DEFAULT_IMAGE, Sandbox


class QualificationTests(unittest.TestCase):
    @requires_docker
    def test_executed_runtime_can_match_and_wrong_image_identity_cannot(self):
        sandbox = Sandbox()
        first = environment_check(sandbox)
        self.assertTrue(first['passed'], first)
        target = {key: first['observed'][key] for key in ('image', 'version', 'implementation')}
        self.assertTrue(environment_check(sandbox, target)['passed'])
        target['image'] = 'sha256:' + '0' * 64
        wrong = environment_check(sandbox, target)
        self.assertFalse(wrong['passed'])
        self.assertIn('image', wrong['error'])

    def test_existing_qualification_evidence_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            saved = root / 'qualification.json'
            saved.write_text('{"preserve":true}')
            with patch('sys.argv', ['qualify_coding', 'unused-fixtures', str(root)]), \
                    patch('ops.qualify_coding.environment_check') as probe:
                with self.assertRaisesRegex(ValueError, 'never overwritten'):
                    main()
                probe.assert_not_called()
            self.assertEqual(saved.read_text(), '{"preserve":true}')

    @requires_docker
    def test_runtime_mismatch_is_recorded_before_any_model_or_task_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixtures = root / 'fixtures'
            fixtures.mkdir()
            (fixtures / 'manifest.json').write_text(json.dumps({
                'sha256': {}, 'environment': {
                    'image': DEFAULT_IMAGE, 'version': '0.0.0', 'implementation': 'CPython'}}))
            config = root / 'config.json'
            config.write_text(json.dumps({'image': DEFAULT_IMAGE}))
            state = root / 'state'
            with patch('sys.argv', ['qualify_coding', str(fixtures), str(state), '--config', str(config)]), \
                    patch('ops.qualify_coding.ModelWorker') as model, \
                    patch('ops.qualify_coding.Factory') as factory:
                self.assertEqual(main(), 2)
                model.assert_not_called()
                factory.assert_not_called()
            receipt = json.loads((state / 'environment.json').read_text())
            self.assertFalse(receipt['passed'])
            self.assertEqual(receipt['observed']['image'], DEFAULT_IMAGE)
            self.assertNotEqual(receipt['observed']['version'], '0.0.0')
            self.assertIn('version', receipt['error'])
            self.assertEqual(receipt['check']['exit_code'], 0)


@unittest.skipUnless(all(shutil.which(tool) for tool in ('bash', 'git', 'jq')), 'bash, git and jq needed')
class TrustedPromotionTests(unittest.TestCase):
    """Controller oracle stays outside an exact remotely fetched candidate."""

    def setUp(self):
        import os
        import subprocess
        self.subprocess = subprocess
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.call('git', 'init', '-q', str(self.repo))
        self.call('git', '-C', str(self.repo), 'config', 'user.email', 'test@local')
        self.call('git', '-C', str(self.repo), 'config', 'user.name', 'test')
        (self.repo / 'tests').mkdir()
        self.controller = self.repo / 'ops/controller'
        self.controller.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / 'ops/controller'
        for name in ('qualify.sh', 'install_qualification.sh'):
            (self.controller / name).write_text((source / name).read_text())
        for name in ('test_engine.py', 'test_queue.py', 'test_serve_apps.py'):
            (self.repo / 'tests' / name).write_text('# ACCEPTED ORACLE\n')
        self.commit()
        self.accepted = self.call('git', '-C', str(self.repo), 'rev-parse', 'HEAD').stdout.strip()
        self.token = self.root / 'token'
        self.token.write_text('fixture-secret')
        self.trace = self.root / 'trace'
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'],
                        FORGEJO_TOKEN_FILE=str(self.token), FORGEJO_API='https://invalid.test/api/v1',
                        GFLO_QUALIFICATION_REMOTE=str(self.repo),
                        GFLO_QUALIFICATION_SUITE=str(self.root / 'suite'),
                        GFLO_QUALIFICATION_STATE=str(self.root / 'state'), TRACE=str(self.trace))
        self.script('curl', '''#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]
payload=json.loads(args[args.index('-d')+1])
with open(os.environ['TRACE'], 'a') as f: f.write(json.dumps(payload)+'\\n')
raise SystemExit(1 if os.environ.get('API_FAIL') == payload['state'] else 0)
''')
        self.script('docker', '''#!/usr/bin/env python3
import os, pathlib, sys
args=sys.argv[1:]
if args[:2] == ['image', 'inspect']:
 print('sha256:'+'1'*64); raise SystemExit(0)
if args[0] == 'rm': raise SystemExit(0)
assert args[0] == 'run'
for option in ['--network', '--cap-drop', '--security-opt', '--read-only', '--user', '--memory', '--memory-swap', '--cpus', '--pids-limit', '--ulimit', '--tmpfs']:
 assert option in args, option
assert args[args.index('--network')+1] == 'none'
mounts=[args[i+1] for i,a in enumerate(args) if a=='--mount']
assert len(mounts)==2 and all(m.endswith(',readonly') for m in mounts)
assert not any('docker.sock' in a or 'fixture-secret' in a for a in args)
paths={m.split('target=')[1].split(',')[0]:pathlib.Path(m.split('source=')[1].split(',')[0]) for m in mounts}
assert 'ACCEPTED ORACLE' in (paths['/trusted']/'tests/test_engine.py').read_text()
assert 'CANDIDATE TESTS' in (paths['/candidate']/'tests/test_engine.py').read_text()
assert not (paths['/candidate']/'.git').exists()
if not os.environ.get('NO_COMPLETION'): print('TRUSTED_OUTCOMES_COMPLETE')
raise SystemExit(int(os.environ.get('DOCKER_RESULT', '0')))
''')
        result = self.run_script('install_qualification.sh', '--revision', self.accepted)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.repo / 'tests/test_engine.py').write_text('# CANDIDATE TESTS\n')
        self.commit()
        self.candidate = self.call('git', '-C', str(self.repo), 'rev-parse', 'HEAD').stdout.strip()
        remote = self.root / 'remote.git'
        self.call('git', 'clone', '-q', '--bare', str(self.repo), str(remote))
        self.env['GFLO_QUALIFICATION_REMOTE'] = str(remote)

    def call(self, *args):
        return self.subprocess.run(args, check=True, capture_output=True, text=True)

    def commit(self):
        self.call('git', '-C', str(self.repo), 'add', '.')
        self.call('git', '-C', str(self.repo), 'commit', '-qm', 'fixture')

    def script(self, name, text):
        file = self.bin / name
        file.write_text(text)
        file.chmod(0o755)

    def run_script(self, name, *args):
        return self.subprocess.run(['bash', str(self.controller / name), *args],
                                   env=self.env, capture_output=True, text=True)

    def states(self):
        return [json.loads(line)['state'] for line in self.trace.read_text().splitlines()]

    def qualify(self, sha=None):
        return self.run_script('qualify.sh', 'gradrix/gflo', sha or self.candidate)

    def test_candidate_tests_cannot_replace_owner_pinned_oracle(self):
        result = self.qualify()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states(), ['pending', 'success'])
        self.assertIn(self.candidate, result.stdout)

    def test_missing_suite_and_manifest_drift_fail_closed(self):
        manifest = self.root / 'suite/manifest.sha256'
        manifest.chmod(0o600)
        manifest.write_text(manifest.read_text().replace('run.py', 'evil.py'))
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])
        self.trace.unlink()
        self.env['GFLO_QUALIFICATION_SUITE'] = str(self.root / 'missing')
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])

    def test_missing_remote_commit_cannot_use_local_head(self):
        self.assertNotEqual(self.qualify('f' * 40).returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])

    def test_killed_or_failed_sandbox_cannot_promote(self):
        self.env['DOCKER_RESULT'] = '137'
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])

    def test_zero_exit_without_completed_suite_cannot_promote(self):
        self.env['NO_COMPLETION'] = '1'
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])

    def test_status_outage_cannot_report_success(self):
        self.env['API_FAIL'] = 'success'
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'success', 'failure'])

    def test_pending_status_outage_never_executes_sandbox(self):
        self.env['API_FAIL'] = 'pending'
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending'])
        self.assertFalse((self.root / 'state' / (self.candidate + '.log')).exists())

    def test_changed_frozen_test_is_rejected_by_manifest(self):
        frozen = self.root / 'suite/tests/test_engine.py'
        frozen.chmod(0o600)
        frozen.write_text('# accidental drift\n')
        self.assertNotEqual(self.qualify().returncode, 0)
        self.assertEqual(self.states(), ['pending', 'failure'])

    def test_wrong_repository_is_refused_before_api(self):
        result = self.run_script('qualify.sh', 'other/repo', self.candidate)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.trace.exists())

    def test_install_requires_explicit_revision_and_refuses_replacement(self):
        self.assertNotEqual(self.run_script('install_qualification.sh').returncode, 0)
        self.assertNotEqual(self.run_script('install_qualification.sh', '--revision', self.candidate).returncode, 0)


if __name__ == '__main__':
    unittest.main()
