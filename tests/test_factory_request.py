"""Issue → pull request (unit 23c, ops/factory/request.py): the engine's step commits land on a gflo/ branch of the
real main, vault files reach the model empty but the pushed branch keeps them, nothing is pushed unless delivered,
and the pull request is opened once."""
import argparse
import io
import json
import subprocess
import time
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'factory'))
import request  # noqa: E402

VAULT = b'$ANSIBLE_VAULT;1.1;AES256\n6162\n'


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=T', '-c', 'user.email=t@l', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class FakePR:
    def __init__(self):
        self.calls = []

    def __call__(self, req, timeout=None):
        self.calls.append((req.full_url, json.loads(req.data), req.headers.get('Authorization')))
        pr = self

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                remote = pr.root/'remote.git'
                branch = pr.calls[-1][1]['head']
                sha = git(remote if remote.exists() else pr.root/'o/r.git','rev-parse',branch)
                repo = dict(full_name='o/r')
                return json.dumps(dict(html_url=f'https://forge/pr/{len(pr.calls)}',state='open',
                    head=dict(ref=branch,sha=sha,repo=repo),base=dict(ref='main',repo=repo))).encode()
        return Response()


class IssueToPR(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        work = self.root / 'work'
        work.mkdir()
        (work / 'app.txt').write_text('one\n')
        (work / 'secrets.yml').write_bytes(VAULT)
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True)
        git(work, 'add', '.')
        git(work, 'commit', '-qm', 'base')
        self.remote = self.root / 'remote.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(work), str(self.remote)], check=True)
        (self.root / 'token').write_text('secret-token\n')
        (self.root / 'req.txt').write_text('Add a line two.')
        (self.root / 'cfg.json').write_text('{"model": "local-a"}')
        self.pr = FakePR()
        self.pr.root = self.root
        self.seen = {}

    def args(self):
        return argparse.Namespace(repo='o/r', issue='7', title='Line two', request=str(self.root / 'req.txt'),
                                  out=str(self.root / 'out' / 'run1'), config=str(self.root / 'cfg.json'),
                                  state=str(self.root / 'st'), environment_store=str(self.root / 'envs'),
                                  api='https://forge/api/v1', token_file=str(self.root / 'token'), remote=str(self.remote),
                                  ledger=str(self.root / 'ledger.jsonl'))

    def fake_engine(self, status='delivered'):
        def run_request(text, repo, out, **kwargs):
            self.seen['runs'] = self.seen.get('runs', 0) + 1
            self.seen['vault'] = (Path(repo) / 'secrets.yml').read_bytes()
            self.seen['text'] = text
            self.seen['protected'] = kwargs.get('config', {}).get('protected_env')
            clone = Path(out) / 'queue' / 'integration'
            subprocess.run(['git', 'clone', '-q', str(repo), str(clone)], check=True)
            git(clone, 'checkout', '-qb', 'gflo/queue')
            for line in ('two', 'three'):
                with (clone / 'app.txt').open('a') as f:
                    f.write(line + '\n')
                git(clone, 'commit', '-qam', f'step {line}')
            record = {'status': status, 'intent': {'objective': 'Lines two and three.'},
                      'plan': {'steps': [{'objective': 'add two'}, {'objective': 'add three'}]},
                      'final': {'summary': 'Both lines added.', 'criteria': [{'criterion': 'app has two', 'met': True}]}}
            (Path(out) / 'record.json').write_text(json.dumps(record))
            return record
        return run_request

    def test_the_owner_runtime_grant_is_told_to_the_build_without_secret_values(self):
        grants = self.root / 'grants'
        grants.mkdir(mode=0o700)
        data = self.root / 'metadata'
        data.mkdir()
        (data / 'catalog.json').write_text(json.dumps({'schema_version': 1, 'hosts': [{'name': 'node-1', 'groups': ['web']}]}))
        env = self.root / 'control.env'
        env.write_text('CATALOG_PATH=/run/gflo/catalog.json\nFORGEJO_READ_TOKEN=tok-very-secret\nAPI_KEY=k-secret\n')
        env.chmod(0o600)
        grant = grants / 'o-r.json'
        grant.write_text(json.dumps({'repo': 'o/r', 'name': 'r', 'network': 'gflo-r-runtime', 'env_file': str(env),
                                     'mounts': [{'source': str(data), 'target': '/run/gflo'}]}))
        grant.chmod(0o600)
        args = self.args()
        args.runtime_directory = str(grants)
        request.run(args, run_request=self.fake_engine(), opener=self.pr)
        text = self.seen['text']
        self.assertTrue(text.startswith('Add a line two.'))
        self.assertIn('CATALOG_PATH=/run/gflo/catalog.json', text)
        self.assertIn('never set them in deploy.json', text)
        self.assertEqual(self.seen['protected'], ['CATALOG_PATH', 'FORGEJO_READ_TOKEN', 'API_KEY'])  # the deploy check knows them
        self.assertIn('FORGEJO_READ_TOKEN: a secret', text)
        self.assertIn('API_KEY: a secret', text)
        self.assertIn('/run/gflo/catalog.json, JSON shaped like: {"schema_version": "int", "hosts": [{"name": "str", "groups": ["str"]}]}', text)
        for secret in ('tok-very-secret', 'k-secret', 'node-1'):
            self.assertNotIn(secret, text)  # names and shapes only: no secret and no catalog data
        grant.chmod(0o644)  # a grant that is not private is refused by the deploy; the build is told nothing from it
        self.assertEqual(request.runtime_contract('o/r', grants), '')
        self.assertEqual(request.runtime_contract('o/other', grants), '')

    def test_a_config_with_the_atom_loop_builds_through_it(self):
        cfg = self.root / 'cfg.json'
        cfg.write_text(json.dumps(dict(json.loads(cfg.read_text()), loop='atoms')))
        import loop
        with mock.patch.object(loop, 'run', self.fake_engine()):
            result = request.run(self.args(), opener=self.pr)
        self.assertEqual((result['phase'], result['outcome']), ('done', 'delivered'))
        self.assertEqual(self.seen['runs'], 1)

    def test_a_delivered_request_becomes_a_branch_of_main_and_one_pull_request(self):
        result = request.run(self.args(), run_request=self.fake_engine(), opener=self.pr)
        self.assertEqual((result['phase'], result['pr']), ('done', 'https://forge/pr/1'))
        branch = 'gflo/issue-7-run1'
        self.assertEqual(self.seen['vault'], b'')  # the model never saw the vault
        log = git(self.remote, 'log', '--format=%s', branch).split('\n')
        self.assertEqual(log, ['step three', 'step two', request.START_MESSAGE, 'base'])  # the vault commit stayed behind
        self.assertIn('name = "remote"', git(self.remote, 'show', f'{branch}:pyproject.toml'))  # no project yet: one started
        self.assertEqual(git(self.remote, 'show', f'{branch}:secrets.yml') + '\n', VAULT.decode())
        self.assertEqual(git(self.remote, 'show', f'{branch}:app.txt'), 'one\ntwo\nthree')
        self.assertEqual(git(self.remote, 'rev-parse', 'main'), git(self.remote, 'rev-parse', f'{branch}~3'))
        url, body, auth = self.pr.calls[0]
        self.assertEqual((url, body['head'], body['base'], auth), ('https://forge/api/v1/repos/o/r/pulls', branch, 'main', 'token secret-token'))
        self.assertIn('For #7. Both lines added.', body['body'])
        self.assertTrue(body['title'].startswith('#7: '))
        self.assertIn('✅ app has two', body['body'])
        # a rerun after done does nothing more
        request.run(self.args(), run_request=self.fake_engine(), opener=self.pr)
        self.assertEqual((len(self.pr.calls), self.seen['runs']), (1, 1))

    def test_a_new_attempt_keeps_the_work_an_earlier_one_had_accepted(self):
        # owner 2026-12-13: each attempt rebuilt from nothing what the last had accepted (control-plane#1: 25 runs)
        first = self.args()
        first.out = str(self.root / 'out' / '100')
        request.run(first, run_request=self.fake_engine(status='rejected'), opener=self.pr)
        self.assertEqual(self.pr.calls, [])
        seen = {}

        def second_engine(text, repo, out, **kwargs):
            seen['app'] = (Path(repo) / 'app.txt').read_text()
            seen['config'] = kwargs['config']
            clone = Path(out) / 'queue' / 'integration'
            subprocess.run(['git', 'clone', '-q', str(repo), str(clone)], check=True)
            git(clone, 'checkout', '-qb', 'gflo/queue')
            with (clone / 'app.txt').open('a') as f:
                f.write('four\n')
            git(clone, 'commit', '-qam', 'step four')
            record = {'status': 'delivered', 'intent': {'objective': 'Lines two to four.'}, 'plan': {'steps': [{'objective': 'add four'}]},
                      'final': {'summary': 'Done.', 'criteria': [{'criterion': 'four lines', 'met': True}]}}
            (Path(out) / 'record.json').write_text(json.dumps(record))
            return record
        second = self.args()
        second.out = str(self.root / 'out' / '200')
        result = request.run(second, run_request=second_engine, opener=self.pr)
        self.assertEqual(seen['app'], 'one\ntwo\nthree\n')  # the new attempt starts from the accepted steps
        self.assertEqual(seen['config']['carried'], [{'run': '100', 'steps': ['step two', 'step three']}])
        model_head = (self.root / 'out' / '200' / 'model_head').read_text().strip()
        self.assertEqual(seen['config']['change_base'], model_head)  # the change is shown with the carried work in it
        self.assertEqual(result['outcome'], 'delivered')
        log = git(self.remote, 'log', '--format=%s', 'gflo/issue-7-200').split('\n')
        self.assertEqual(log, ['step four', 'step three', 'step two', request.START_MESSAGE, 'base'])  # one start commit

    def test_a_run_stopped_in_a_repair_round_carries_that_round_s_work(self):
        # control-plane#1 2026-12-13: the first round's clone was carried (3 steps), the repair round's (8) was not
        def two_rounds(text, repo, out, **kwargs):
            for name, lines in (('queue', ('two',)), ('queue-r1', ('two', 'three'))):
                clone = Path(out) / name / 'integration'
                subprocess.run(['git', 'clone', '-q', str(repo), str(clone)], check=True)
                git(clone, 'checkout', '-qb', 'gflo/queue')
                for line in lines:
                    with (clone / 'app.txt').open('a') as f:
                        f.write(line + '\n')
                    git(clone, 'commit', '-qam', f'step {line}')
                (Path(out) / name / 'queue.json').write_text('{}')
                time.sleep(0.02)  # the repair round's queue is the newer one
            record = {'status': 'stopped'}
            (Path(out) / 'record.json').write_text(json.dumps(record))
            return record
        first = self.args()
        first.out = str(self.root / 'out' / '100')
        request.run(first, run_request=two_rounds, opener=self.pr)
        seen = {}

        def engine(text, repo, out, **kwargs):
            seen['app'], seen['config'] = (Path(repo) / 'app.txt').read_text(), kwargs['config']
            return {'status': 'rejected'}
        second = self.args()
        second.out = str(self.root / 'out' / '200')
        request.run(second, run_request=engine, opener=self.pr)
        self.assertEqual(seen['app'], 'one\ntwo\nthree\n')
        self.assertEqual(seen['config']['carried'], [{'run': '100', 'steps': ['step two', 'step three']}])

    def test_carried_work_that_no_longer_applies_is_left_behind(self):
        first = self.args()
        first.out = str(self.root / 'out' / '100')
        request.run(first, run_request=self.fake_engine(status='rejected'), opener=self.pr)
        work = self.root / 'w3'  # main moved on and changed the same line
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(work)], check=True)
        (work / 'app.txt').write_text('one\nTWO\n')
        git(work, 'commit', '-qam', 'main changed')
        git(work, 'push', '-q', 'origin', 'HEAD:main')
        seen = {}

        def engine(text, repo, out, **kwargs):
            seen['app'], seen['config'] = (Path(repo) / 'app.txt').read_text(), kwargs['config']
            return {'status': 'rejected'}
        second = self.args()
        second.out = str(self.root / 'out' / '200')
        request.run(second, run_request=engine, opener=self.pr)
        self.assertEqual(seen['app'], 'one\nTWO\n')  # a clean start from main
        self.assertNotIn('carried', seen['config'])
        self.assertEqual(git(self.root / 'out' / '200' / 'repo', 'status', '--porcelain'), '')

    def test_a_new_project_links_its_pull_request_to_the_issue_where_it_was_asked(self):
        args = self.args()
        args.thread = 'o/lab#3'
        request.run(args, run_request=self.fake_engine(), opener=self.pr)
        url, body, _ = self.pr.calls[0]
        self.assertEqual((url, body['title']), ('https://forge/api/v1/repos/o/r/pulls', 'o/lab#3: ' + args.title))
        self.assertTrue(body['body'].startswith('For o/lab#3. Both lines added.'))

    def test_each_build_has_its_own_queue_state_so_builds_can_overlap(self):
        seen = []
        real = request.engine.queue_runner
        request.engine.queue_runner = lambda state, store: seen.append(state) or real(state, store)
        self.addCleanup(setattr, request.engine, 'queue_runner', real)
        for name in ('run1', 'run2'):
            args = self.args()
            args.state, args.out = None, str(self.root / 'out' / name)
            request.run(args, run_request=self.fake_engine(), opener=self.pr)
        self.assertEqual(seen, [str(self.root / 'out' / 'run1' / 'state'), str(self.root / 'out' / 'run2' / 'state')])

    def test_a_repository_with_a_project_gets_no_start_commit(self):
        work = self.root / 'w2'
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(work)], check=True)
        (work / 'pyproject.toml').write_text('[project]\nname = "mine"\n')
        git(work, 'add', '.')
        git(work, 'commit', '-qm', 'project')
        git(work, 'push', '-q', 'origin', 'HEAD:main')
        request.run(self.args(), run_request=self.fake_engine(), opener=self.pr)
        log = git(self.remote, 'log', '--format=%s', 'gflo/issue-7-run1').split('\n')
        self.assertEqual(log[:3], ['step three', 'step two', 'project'])
        self.assertEqual(git(self.remote, 'show', 'gflo/issue-7-run1:pyproject.toml'), '[project]\nname = "mine"')

    def test_the_engine_may_add_packages_and_the_last_repair_round_is_delivered(self):  # QA F2 (M9)
        kwargs = {}

        def engine_with_repair(text, repo, out, **kw):
            kwargs.update(kw)
            record = self.fake_engine()(text, repo, out, **kw)
            moved = Path(out) / 'queue-r1' / 'integration'
            moved.parent.mkdir(parents=True)
            (Path(out) / 'queue' / 'integration').rename(moved)
            record['integration'] = str(moved)
            return record
        result = request.run(self.args(), run_request=engine_with_repair, opener=self.pr)
        self.assertEqual((result['phase'], kwargs.get('add_dependencies')), ('done', True))
        self.assertIn('three', git(self.remote, 'show', 'gflo/issue-7-run1:app.txt'))

    def test_a_clone_interrupted_before_it_was_ready_starts_again(self):  # QA F4
        args = self.args()
        (Path(args.out) / 'repo' / '.git').mkdir(parents=True)  # a clone that died half way: no model_head mark
        self.assertEqual(request.run(args, run_request=self.fake_engine(), opener=self.pr)['phase'], 'done')

    def ledger(self):
        path = self.root / 'ledger.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_every_finished_run_is_remembered_once_with_what_failed_and_never_the_token(self):
        request.run(self.args(), run_request=self.fake_engine(), opener=self.pr)
        request.run(self.args(), run_request=self.fake_engine(), opener=self.pr)  # done already: no second line
        args = self.args()
        args.out = str(self.root / 'out' / 'stopped')

        def stopped(text, repo, out, **kw):
            record = self.fake_engine('stopped')(text, repo, out, **kw)
            record.update(steps={'done': {'parse': {'status': 'accepted', 'commit': 'c1'},
                                          'store': {'status': 'exhausted', 'acceptance': 'Frozen environment manifest changed'}}},
                          repairs=[{'failed_step': 'store', 'diagnosis': 'edited the manifest', 'action': 'retry'}])
            (Path(out) / 'record.json').write_text(json.dumps(record))
            return record
        request.run(args, run_request=stopped, opener=self.pr)
        args = self.args()
        args.out, args.remote = str(self.root / 'out' / 'failed'), str(self.root / 'missing.git')
        request.run(args, run_request=self.fake_engine(), opener=self.pr)
        lines = self.ledger()
        self.assertEqual([l['outcome'] for l in lines], ['delivered', 'stopped', 'failed'])
        self.assertEqual(lines[1]['failed_steps'], {'store': {'status': 'exhausted', 'acceptance': 'Frozen environment manifest changed'}})
        self.assertEqual(lines[1]['repairs'][0]['diagnosis'], 'edited the manifest')
        self.assertIn('missing.git', lines[2]['error'])
        self.assertNotIn('secret-token', (self.root / 'ledger.jsonl').read_text())
        self.assertIsNone(json.loads((self.root / 'out' / 'run1' / 'status.json').read_text()).get('error'))

    def test_nothing_is_pushed_unless_delivered(self):
        for status in ('stopped', 'rejected', 'needs owner'):
            with self.subTest(status=status):
                args = self.args()
                args.out = str(self.root / 'out' / status.replace(' ', '-'))
                result = request.run(args, run_request=self.fake_engine(status), opener=self.pr)
                self.assertEqual((result['phase'], result['outcome']), ('done', status))
        self.assertEqual(git(self.remote, 'branch', '--list', 'gflo/*'), '')
        self.assertEqual(self.pr.calls, [])

    def test_earlier_runs_of_the_same_request_are_summarised_for_the_next_attempt(self):
        runs = self.root / 'changes' / 'o-lab-1'
        for name, record, state, deploy in [
                ('100', {'status': 'rejected', 'plan': {'steps': [{'id': 'a', 'objective': 'add a'}, {'id': 'end-to-end', 'objective': 'e2e'}]},
                         'final': {'criteria': [{'criterion': 'shows b', 'met': False, 'evidence': 'no b'}]},
                         'repairs': [{'diagnosis': 'b never wired'}]}, {'phase': 'done', 'outcome': 'rejected'}, None),
                ('200', {'status': 'delivered', 'plan': {'steps': [{'id': 'b', 'objective': 'add b'}]}},
                 {'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git/x/pulls/8'}, {'phase': 'failed', 'error': 'health must be a path'}),
                ('.stopped-150', {'status': 'stopped'}, {}, None)]:
            (runs / name / 'engine').mkdir(parents=True)
            (runs / name / 'engine' / 'record.json').write_text(json.dumps(record))
            (runs / name / 'status.json').write_text(json.dumps(state))
            if deploy:
                (runs / name / 'deploy').mkdir()
                (runs / name / 'deploy' / 'status.json').write_text(json.dumps(deploy))
        (runs / '200' / 'checks.txt').write_text('CI / test: failure\nFAILED test_x - assert 403 == 200\n')
        (runs / '300').mkdir()
        attempts = request.earlier_attempts(runs / '300')
        self.assertEqual([a['run'] for a in attempts], ['100', '200'])  # oldest first, the current and set-aside runs left out
        self.assertEqual(attempts[0], {'run': '100', 'outcome': 'rejected', 'plan': ['add a'], 'repairs': ['b never wired'],
                                       'unmet': ['shows b: no b']})
        self.assertEqual((attempts[1]['deploy'], attempts[1]['pull_request']), ('health must be a path', 'https://git/x/pulls/8'))
        self.assertIn('assert 403 == 200', attempts[1]['checks'])

    def test_an_atom_loop_stop_tells_the_next_attempt_its_failing_tests(self):
        run = self.root / 'runs' / '7' / 'engine'
        run.mkdir(parents=True)
        run.joinpath('record.json').write_text(json.dumps({'status': 'stopped', 'outcome': {
            'stopped_at': 'refresh', 'evidence': {'atom': 'refresh', 'log_tail': 'model turn 20/20',
                                                  'checks': 'E   Exception: Connection closed while reading from the driver'}}}))
        attempt, = request.earlier_attempts(self.root / 'runs' / '8')
        self.assertIn('Connection closed', attempt['evidence']['checks'])
        self.assertNotIn('log_tail', attempt['evidence'])

    def test_the_engine_is_handed_the_earlier_runs_of_the_request(self):
        earlier = self.root / 'out' / '5' / 'engine'
        earlier.mkdir(parents=True)
        (earlier / 'record.json').write_text(json.dumps({'status': 'stopped', 'outcome': {'stopped_at': 'parse'}}))
        seen = {}

        def engine_seeing(text, repo, out, **kw):
            seen.update(kw)
            return self.fake_engine()(text, repo, out, **kw)
        request.run(self.args(), run_request=engine_seeing, opener=self.pr)
        self.assertEqual(seen['earlier'], [{'run': '5', 'outcome': 'stopped', 'stopped_at': 'parse'}])

    def test_a_plan_file_reaches_the_engine_and_earlier_prints_the_attempts(self):
        (self.root / 'plan.json').write_text('{"steps": [{"id": "a", "objective": "b"}], "different": "c"}')
        seen = {}

        def engine_seeing(text, repo, out, **kw):
            seen.update(kw)
            return self.fake_engine()(text, repo, out, **kw)
        args = self.args()
        args.plan = str(self.root / 'plan.json')
        request.run(args, run_request=engine_seeing, opener=self.pr)
        self.assertEqual(seen['plan']['different'], 'c')
        (self.root / 'out' / '5' / 'engine').mkdir(parents=True)
        (self.root / 'out' / '5' / 'engine' / 'record.json').write_text('{"status": "stopped"}')
        with mock.patch('sys.stdout', new_callable=io.StringIO) as printed:
            self.assertEqual(request.main(['earlier', '--out', str(self.root / 'out' / '6')]), 0)
        self.assertEqual([a['run'] for a in json.loads(printed.getvalue())], ['5'])
        self.assertEqual(request.earlier_attempts(self.root / 'nowhere' / '1'), [])

    def test_a_zone_search_returns_the_results_and_the_top_page(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            text = '1. Title\n   https://docs.example/a\n   snippet' if argv[6] == 'search' else 'URL: https://docs.example/a\n\nPage text'
            return subprocess.CompletedProcess(argv, 0, stdout=text, stderr='')
        found = request.zone_search('uvicorn bind', run=run)
        self.assertEqual(calls[0][:7], ['docker', 'run', '--rm', '--network', 'gflo-research', 'gflo-webtool', 'search'])
        self.assertEqual(calls[1][6:8], ['fetch', 'https://docs.example/a'])
        self.assertTrue(found.startswith('1. Title') and found.endswith('Page text'))
        self.assertFalse(request.zone_up(run=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError())))

    def test_repairs_get_web_search_only_when_the_research_zone_is_up(self):
        for up, expected in ((True, request.zone_search), (False, None)):
            seen = {}

            def engine_seeing(text, repo, out, **kw):
                seen.update(kw)
                return self.fake_engine()(text, repo, out, **kw)
            args = self.args()
            args.out = str(self.root / 'out' / f'zone-{up}')
            with self.subTest(up=up), mock.patch.object(request, 'zone_up', lambda: up):
                request.run(args, run_request=engine_seeing, opener=self.pr)
                self.assertIs(seen['web'], expected)

    def test_the_token_never_appears_in_a_command_line(self):
        argv, real = [], subprocess.run

        def spy(cmd, *a, **k):
            argv.append(' '.join(map(str, cmd)))
            return real(cmd, *a, **k)
        request.subprocess.run = spy
        self.addCleanup(setattr, request.subprocess, 'run', real)
        args = self.args()  # the real URL from --api, not the test remote (QA 23c F3)
        args.remote, args.api = None, f'file://{self.root}/api/v1'
        (self.root / 'o').mkdir()
        self.remote.rename(self.root / 'o' / 'r.git')
        self.assertEqual(request.run(args, run_request=self.fake_engine(), opener=self.pr)['phase'], 'done')
        self.assertTrue(any('push' in c for c in argv) and any('clone' in c for c in argv))
        self.assertFalse([c for c in argv if 'secret-token' in c])

    def test_direct_pr_for_unreviewed_commit_is_never_delivered(self):
        def changed(req,timeout):
            row = json.loads(self.pr(req).read())
            row['head']['sha']='different'
            return io.BytesIO(json.dumps(row).encode())
        result=request.run(self.args(),run_request=self.fake_engine(),opener=changed)
        self.assertEqual(result['phase'],'reconciling')
        self.assertNotIn('pr',result)

    def test_uncertain_publication_reconciles_exact_remote_without_rebuilding(self):
        import io
        args = self.args()
        calls = []
        visible = []
        def lost(req, timeout):
            calls.append(req.get_method())
            if req.get_method() == 'POST':
                raise TimeoutError
            return io.BytesIO(json.dumps(visible).encode())
        first = request.run(args, run_request=self.fake_engine(), opener=lost)
        self.assertEqual(first['phase'], 'reconciling')
        match = dict(state='open', head=dict(ref=first['branch'],sha=first['head'],repo=dict(full_name='o/r')),
                     base=dict(ref='main',repo=dict(full_name='o/r')),html_url='https://forge/o/r/pulls/4')
        visible.append(dict(match,head=dict(match['head'],sha='wrong')))
        self.assertEqual(request.run(args,run_request=self.fake_engine(),opener=lost)['phase'],'reconciling')
        visible[:] = [match]
        recovered = request.run(args,run_request=self.fake_engine(),opener=lost)
        self.assertEqual(recovered['pr'],match['html_url'])
        self.assertEqual(recovered['phase'],'done')
        self.assertEqual(self.seen['runs'],1)
        self.assertEqual(calls.count('POST'),1)

    def test_restart_after_push_and_before_memory_ack(self):
        from unittest.mock import patch
        args = self.args()
        real = request.git
        def crash(repo,*cmd,**kwargs):
            result = real(repo,*cmd,**kwargs)
            if cmd[0]=='push':
                raise KeyboardInterrupt
            return result
        with patch.object(request,'git',side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                request.run(args,run_request=self.fake_engine(),opener=self.pr)
        out = Path(args.out)
        self.assertEqual(request.status(out)['phase'],'publishing')
        recovered = request.run(args,run_request=self.fake_engine(),opener=self.pr)
        self.assertEqual(recovered['phase'],'done')
        request.status(out,remembered=False)
        request.run(args,run_request=self.fake_engine(),opener=self.pr)
        self.assertEqual(len(Path(args.ledger).read_text().splitlines()),1)
        self.assertEqual(len(self.pr.calls),1)
        self.assertEqual(self.seen['runs'],1)

    def test_interrupted_checkpoint_keeps_previous_generation(self):
        out = self.root
        request.status(out,phase='engine')
        with self.assertRaises(TypeError):
            request.status(out,phase='done',invalid=object())
        self.assertEqual(request.status(out),dict(phase='engine'))

    def test_reading_status_does_not_change_checkpoint(self):
        out = self.root
        request.status(out,phase='engine')
        path = out/'status.json'
        import os
        os.utime(path,(1,1))
        request.status(out)
        self.assertEqual(path.stat().st_mtime,1)

    def test_a_failure_is_recorded_without_the_token(self):
        args = self.args()
        args.remote = str(self.root / 'missing.git')
        result = request.run(args, run_request=self.fake_engine(), opener=self.pr)
        self.assertEqual(result['phase'], 'failed')
        self.assertNotIn('secret-token', json.dumps(result))
        self.assertNotIn('secret-token', (Path(args.out) / 'status.json').read_text())


if __name__ == '__main__':
    unittest.main()
