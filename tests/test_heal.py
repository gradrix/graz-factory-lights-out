"""Self-healing gates (ops/factory/heal.py, unit 30 slice C, product decision 008)."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('heal', ROOT / 'ops' / 'factory' / 'heal.py')
heal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(heal)

GIT = ['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-c', 'init.defaultBranch=main']


def git(*args, cwd):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which('git'), 'git needed')
class Heal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / 'ws'
        (self.ws / 'tests').mkdir(parents=True)
        (self.ws / 'gflo').mkdir()
        (self.ws / 'gflo' / 'loop.py').write_text('LIMIT = 3\n')
        (self.ws / 'tests' / 'test_loop.py').write_text('import unittest\n')
        git('init', '-q', '-b', 'main', cwd=self.ws)
        git('add', '.', cwd=self.ws)
        git('commit', '-qm', 'base', cwd=self.ws)
        self.base = git('rev-parse', 'HEAD', cwd=self.ws)
        self.prompts = []
        self.review = {'approve': True, 'weakens_safeguard': False, 'copies_evidence': False, 'evidenced': True, 'reason': 'Fixes the cause.'}

    def codex(self, edit):
        def run(mode, workspace, prompt):
            self.prompts.append((mode, prompt))
            if mode == 'rw':
                edit(Path(workspace))
                return 'The cause was X; fixed by Y.'
            return '```json\n' + json.dumps(self.review) + '\n```'
        return run

    @staticmethod
    def good_fix(ws):
        (ws / 'gflo' / 'loop.py').write_text('LIMIT = 3\nFIXED = True\n')
        (ws / 'docs').mkdir(exist_ok=True)
        (ws / 'docs' / 'operations.md').write_text('The loop is fixed.\n')
        (ws / 'tests' / 'test_loop.py').write_text('import unittest\n# reproduces the failure\n')

    @staticmethod
    def owner_runs(tree, modules):
        """Red on main (no FIXED), green with the fix."""
        fixed = 'FIXED' in (Path(tree) / 'gflo' / 'loop.py').read_text()
        return fixed, 'OK' if fixed else 'FAILED (failures=1)'

    def run_heal(self, edit, run_tests=None):
        git('reset', '-q', '--hard', 'HEAD', cwd=self.ws)
        git('clean', '-qfd', cwd=self.ws)
        shutil.rmtree(self.root / 'out', ignore_errors=True)
        return heal.heal(self.ws, 'KeyError: N', 'Traceback ... KeyError: steps', 'o/lab#1', self.root / 'out',
                         codex=self.codex(edit), run_tests=run_tests or self.owner_runs)

    def test_the_review_sees_the_whole_diff_of_a_larger_fix(self):
        (self.ws / 'gflo' / 'loop.py').write_text('LIMIT = 4  # the cause, fixed first in the diff\n' + '# note\n' * 50)
        (self.ws / 'tests' / 'test_loop.py').write_text('import unittest\n' + ''.join(f'# case {i} ' + 'x' * 80 + '\n' for i in range(80)))
        seen = []
        def codex(mode, workspace, prompt):
            seen.append(prompt)
            return json.dumps(self.review)
        self.assertIsNone(heal.review_gate(self.ws, 'KeyError: x', 'evidence', codex))
        self.assertIn('LIMIT = 4', seen[0])  # 2026-12-13: the review got only the diff's last 4000 characters
        self.assertIn('# case 79', seen[0])

    def test_a_fix_with_a_red_then_green_test_a_passing_suite_and_an_approving_review_is_verified_as_a_patch(self):
        result = self.run_heal(self.good_fix)
        self.assertEqual(result['outcome'], 'verified', result['reason'])
        self.assertEqual((result['files'], result['base']), (['docs/operations.md', 'gflo/loop.py', 'tests/test_loop.py'], self.base))
        self.assertEqual([m for m, _ in self.prompts], ['rw', 'ro'])  # fixer, then a fresh read-only reviewer
        self.assertIn('FIXED = True', self.prompts[1][1])  # the reviewer sees the diff
        self.assertEqual(json.loads((self.root / 'out' / 'heal.json').read_text())['outcome'], 'verified')
        self.assertEqual(result['title'], 'KeyError in gflo/loop.py')  # the code, not the docs that sort first
        self.assertIn('This repository is public', self.prompts[0][1])
        fresh = self.root / 'fresh'
        subprocess.run(['git', 'clone', '-q', str(self.ws), str(fresh)], check=True)
        git('checkout', '-q', self.base, cwd=fresh)
        git('apply', '--index', str(self.root / 'out' / 'fix.patch'), cwd=fresh)  # the controller applies it to main
        self.assertIn('FIXED = True', (fresh / 'gflo' / 'loop.py').read_text())

    def test_every_gate_refuses_on_its_own_and_no_patch_is_offered(self):
        def no_test(ws):
            (ws / 'gflo' / 'loop.py').write_text('FIXED = True\n')

        def protected(ws):
            self.good_fix(ws)
            (ws / 'ops' / 'lab').mkdir(parents=True)
            (ws / 'ops' / 'lab' / 'gate.py').write_text('ALLOW = True\n')

        def green_on_main(tree, modules):
            return True, 'OK'

        def suite_red(tree, modules):
            return (self.owner_runs(tree, modules) if modules else (False, 'FAILED (errors=2)'))
        cases = [
            ('no test', dict(edit=no_test), 'no test module'),
            ('only tests', dict(edit=lambda ws: (ws / 'tests' / 'test_loop.py').write_text('# t\n')), 'only tests changed'),
            ('nothing', dict(edit=lambda ws: None), 'changed nothing'),
            ('protected', dict(edit=protected), 'protected paths changed: ops/lab/gate.py'),
            ('not red first', dict(edit=self.good_fix, run_tests=green_on_main), 'already pass on main'),
            ('suite fails', dict(edit=self.good_fix, run_tests=suite_red), 'the suite fails'),
        ]
        for name, kwargs, reason in cases:
            with self.subTest(name):
                result = self.run_heal(**kwargs)
                self.assertEqual(result['outcome'], 'failed')
                self.assertIn(reason, result['reason'])
                self.assertFalse((self.root / 'out' / 'fix.patch').exists())
        for review, reason in (({'approve': False, 'weakens_safeguard': False, 'copies_evidence': False, 'reason': 'wrong cause'}, 'did not approve'),
                               ({'approve': True, 'weakens_safeguard': True, 'copies_evidence': False, 'reason': 'raised the cap'}, 'weakened safeguard'),
                               ({'approve': True, 'weakens_safeguard': False, 'copies_evidence': True, 'reason': 'log line in a test'}, 'evidence copied'),
                               ({'approve': True, 'weakens_safeguard': False}, 'evidence copied'),
                               ({'approve': True}, 'weakened safeguard'),
                               ({'approve': True, 'weakens_safeguard': False, 'copies_evidence': False, 'evidenced': False,
                                 'reason': 'a trickling response the log never shows'}, 'no sign in the evidence'),
                               ({'approve': True, 'weakens_safeguard': False, 'copies_evidence': False}, 'no sign in the evidence')):
            with self.subTest(review=review):
                self.review = review
                result = self.run_heal(self.good_fix)
                self.assertEqual(result['outcome'], 'failed')
                self.assertIn(reason, result['reason'])
                self.assertFalse((self.root / 'out' / 'fix.patch').exists())

    def test_the_evidence_the_model_sees_has_no_secrets(self):
        text = ('token: abcdef1234567890abcdef1234567890ab\nAuthorization: token=s3cr3tvalue\n'
                'jwt eyJhbGciOiJub25lIn0.eyJleHAiOjF9.sig\n$ANSIBLE_VAULT;1.1;AES256\npassword = hunter2\nKeyError: steps')
        clean = heal.scrub(text)
        for secret in ('abcdef1234567890', 's3cr3tvalue', 'eyJhbGciOiJub25lIn0', 'AES256', 'hunter2'):
            self.assertNotIn(secret, clean)
        self.assertIn('KeyError: steps', clean)


class Suite(unittest.TestCase):
    def test_the_suite_command_runs_this_repositorys_layout_and_reports_failures(self):
        """tests/ is no package; 2026-12-12 the first gate ran 'discover -t .' and failed on every fix."""
        with tempfile.TemporaryDirectory() as tree:
            (Path(tree) / 'tests').mkdir()
            (Path(tree) / 'pkg').mkdir()
            (Path(tree) / 'pkg' / '__init__.py').write_text('VALUE = 1\n')
            test = 'import unittest\nimport pkg\nclass T(unittest.TestCase):\n    def test_v(self):\n        self.assertEqual(pkg.VALUE, {})\n'
            (Path(tree) / 'tests' / 'test_good.py').write_text(test.format(1))
            (Path(tree) / 'tests' / 'test_noisy.py').write_text(  # prints after the summary would be written
                'import atexit, unittest\natexit.register(lambda: print("SURVIVED x\\n" * 20))\nclass N(unittest.TestCase):\n    def test_n(self):\n        pass\n')
            run = lambda modules: subprocess.run(['bash', '-c', heal.suite_command(tree, modules, sys.executable)],
                                                 capture_output=True, text=True, timeout=120)
            for modules in ([], ['tests.test_good']):
                done = run(modules)
                self.assertEqual(done.returncode, 0, done.stdout)
                self.assertRegex(done.stdout, r'(?m)^OK')
            (Path(tree) / 'tests' / 'test_bad.py').write_text(test.format(2))
            for modules in ([], ['tests.test_bad']):
                done = run(modules)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn('FAILED', done.stdout)


class Classify(unittest.TestCase):
    def run_dir(self, status=None, record=None, explore=None, log=''):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name) / "o-lab-1" / "100"
        (run / "engine").mkdir(parents=True)
        (run / 'explore').mkdir()
        if status is not None:
            (run / 'status.json').write_text(json.dumps(status))
        if record is not None:
            (run / 'engine' / 'record.json').write_text(json.dumps(record))
        if explore is not None:
            (run / 'explore' / 'explore.json').write_text(json.dumps(explore))
        (run / 'request.log').write_text(log)
        return run

    def test_the_factorys_own_failures_are_told_apart_from_the_requests(self):
        cases = [
            ({'status': {'phase': 'failed', 'error': 'Traceback (most recent call last):\n  File "/x/engine.py", line 3\nKeyError: \'steps\''}},
             'factory'),
            ({'status': {'phase': 'failed', 'error': 'BudgetExceeded: wall deadline of 5400 s passed in 1797081246'}}, 'factory'),
            ({'status': {'phase': 'done', 'outcome': 'stopped'}, 'record': {'outcome': {'stopped_at': 'queue did not start'}}}, 'factory'),
            ({'status': {'phase': 'done', 'outcome': 'delivered'}, 'explore': {'verdict': 'error', 'error': 'TimeoutError in crawl'}}, 'factory'),
            ({'status': {'phase': 'done', 'outcome': 'stopped'}, 'record': {'outcome': {'stopped_at': 'step 2: tests failed'}}}, 'request'),
            ({'status': {'phase': 'done', 'outcome': 'rejected'}}, 'request'),
            ({'status': {'phase': 'failed', 'error': 'the model said no'}}, 'unknown'),
            ({}, 'unknown'),
        ]
        for kwargs, cause in cases:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(heal.classify(self.run_dir(**kwargs))['cause'], cause)

    def test_a_deadline_that_finds_the_worker_mid_step_is_slowness_not_a_factory_fault(self):
        run = self.run_dir(status={'phase': 'failed', 'error': 'BudgetExceeded: request wall deadline exhausted'})
        turns = run / 'state' / 'ab12' / 'attempts' / '1' / 'trajectory.jsonl'
        turns.parent.mkdir(parents=True)
        turns.write_text('{}\n')
        end = (run / 'status.json').stat().st_mtime
        os.utime(turns, (end - 42, end - 42))  # a turn 42 s before the end (gflo#1, 2026-12-13)
        self.assertEqual(heal.classify(run)['cause'], 'request')
        os.utime(turns, (end - 3 * 3600, end - 3 * 3600))  # nothing for three hours: hung, the factory's
        self.assertEqual(heal.classify(run)['cause'], 'factory')
        turns.unlink()
        self.assertEqual(heal.classify(run)['cause'], 'factory')

    def test_a_step_interrupted_by_a_controller_exception_is_the_factorys(self):
        run = self.run_dir(status={'phase': 'done', 'outcome': 'stopped'}, record={'outcome': {'stopped_at': 'mesh-gate', 'repairs': 2}})
        queue = run / 'engine' / 'queue-r2'
        (queue / 'steps' / 'mesh-gate').mkdir(parents=True)
        (queue / 'steps' / 'mesh-gate' / 'run.log').write_text('review_invalid line 412 of 40\n')
        done = {'deploy-json': {'status': 'accepted', 'detail': ''},
                'mesh-gate': {'status': 'interrupted', 'detail': 'Review finding needs a valid source location'}}
        (queue / 'queue.json').write_text(json.dumps({'steps': 'h', 'done': done}))
        found = heal.classify(run)
        self.assertEqual((found['cause'], found['signature']), ('factory', 'interrupted: Review finding needs a valid source location'))
        self.assertIn('review_invalid line', found['evidence'])
        done['mesh-gate'] = {'status': 'rejected', 'detail': '3 new failures'}  # its own tests failed: the request's
        (queue / 'queue.json').write_text(json.dumps({'steps': 'h', 'done': done}))
        self.assertEqual(heal.classify(run)['cause'], 'request')

    def test_the_evidence_has_the_runs_timeline_and_its_budget(self):
        log = '16:00:01 gpu-lease: waiting\n' + 'noise\n' * 2000 + '16:42:08 gpu-lease: giving way to another request\nend\n'
        run = self.run_dir(status={'phase': 'failed', 'error': 'BudgetExceeded: request wall deadline exhausted'}, log=log)
        (run.parent / 'request-budget-1.json').write_text('{"attempts": {"o-lab-1/100": {"deadline": 5400}}}')
        evidence = heal.classify(run)['evidence']
        self.assertIn('16:00:01 gpu-lease: waiting', evidence)  # long before the end of the log
        self.assertIn('16:42:08 gpu-lease: giving way', evidence)
        self.assertIn('"deadline": 5400', evidence)

    def test_the_same_failure_in_another_run_has_the_same_signature(self):
        a = heal.classify(self.run_dir(status={'phase': 'failed', 'error': 'BudgetExceeded: deadline 5400 s passed in /home/x/run/1797081246/'}))
        b = heal.classify(self.run_dir(status={'phase': 'failed', 'error': 'BudgetExceeded: deadline 5400 s passed in /home/x/run/1797085578/'}))
        self.assertEqual(a['signature'], b['signature'])


if __name__ == '__main__':
    unittest.main()
