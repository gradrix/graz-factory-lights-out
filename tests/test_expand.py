import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ops.apps import expand

TESTS = 'def test_a(page):\n    page.goto("/")\n    assert page.text_content("#q")\n\n\ndef test_b(page):\n    assert 1\n'
SPEC = {'objective': 'Build a page. ' * 30, 'steps': ['Create index.html', 'Create app.js'], 'tests': TESTS}


class Remote:
    def __init__(self, output):
        self.output, self.staged = output, []

    def stage(self, src, tests):
        self.staged.append(((Path(src) / 'index.html').read_text(), (Path(tests) / 'test_app.py').read_text()))
        return False, self.output


class Client:
    def __init__(self, answers):
        self.answers, self.config, self.users = list(answers), {'model': 'm', 'reasoning': 'high'}, []

    def request(self, path, body, timeout=None):
        self.users.append(body['messages'][1]['content'])
        return {'choices': [{'message': {'content': json.dumps(self.answers.pop(0))}}]}


class GuardTests(unittest.TestCase):
    def test_tests_that_all_fail_on_a_blank_page_pass_the_guard(self):
        remote = Remote('2 failed in 1.0s')
        self.assertEqual(expand.guard(SPEC, remote), [])
        self.assertIn('blank', remote.staged[0][0])

    def test_a_test_passing_on_a_blank_page_is_refused(self):
        problems = expand.guard(SPEC, Remote('1 failed, 1 passed in 1.0s'))
        self.assertIn('every test must fail', problems[0])

    def test_unparseable_or_empty_tests_are_refused_before_staging(self):
        remote = Remote('')
        self.assertIn('do not parse', expand.guard(dict(SPEC, tests='def ('), remote)[0])
        self.assertIn('no test_', expand.guard(dict(SPEC, tests='x = 1\n'), remote)[0])
        self.assertEqual(remote.staged, [])

    def test_an_unreadable_answer_is_a_refusal_not_a_crash(self):
        class Cut(Client):
            def request(self, path, body, timeout=None):
                self.users.append(body['messages'][1]['content'])
                if len(self.users) == 1:
                    return {'choices': [{'message': {'content': '{"objective": "unterminated'}, 'finish_reason': 'length'}]}
                return super().request(path, body, timeout)
        client = Cut([SPEC])
        with tempfile.TemporaryDirectory() as out:
            expand.expand('date', 'ask her out', out, client, Remote('2 failed'))
        self.assertIn('finish_reason length', client.users[1])

    def test_tests_that_error_instead_of_failing_are_refused(self):
        self.assertIn('errored', expand.guard(SPEC, Remote('2 errors in 1.0s'))[0])

    def test_short_objective_is_refused(self):
        self.assertIn('objective', expand.guard(dict(SPEC, objective='tiny'), Remote('2 failed'))[0])


class ExpandTests(unittest.TestCase):
    def test_a_refused_spec_is_sent_back_once_with_the_reason(self):
        bad = dict(SPEC, tests='x = 1\n')
        client = Client([bad, SPEC])
        with tempfile.TemporaryDirectory() as out:
            expand.expand('date', 'ask her out', out, client, Remote('2 failed'))
            task = json.loads((Path(out) / 'task' / 'task.json').read_text())
            self.assertEqual((Path(out) / 'tests' / 'test_app.py').read_text(), TESTS)
            self.assertTrue((Path(out) / 'task' / 'acceptance' / 'check.py').is_file())
            self.assertTrue((Path(out) / 'task' / 'source' / '.git').is_dir())
        self.assertIn('refused by the controller', client.users[1])
        self.assertIn('1. Create index.html', task['objective'])
        self.assertIn("script-src 'self'", task['objective'])
        self.assertEqual(task['test_command'], task['checks'][0])
        self.assertNotIn('test_a', task['objective'])  # the gate tests are not shown to the coder

    def test_a_skill_is_appended_to_the_expander_instructions(self):
        seen = []

        class Spy(Client):
            def request(self, path, body, timeout=None):
                seen.append(body['messages'][0]['content'])
                return super().request(path, body, timeout)
        with tempfile.TemporaryDirectory() as out:
            spec = expand.expand('date', 'ask her out', out, Spy([SPEC]), Remote('2 failed'), skill='SKILLTEXT')
        self.assertTrue(seen[0].startswith(expand.SYSTEM) and seen[0].endswith('SKILLTEXT'))
        self.assertEqual(spec['arm'], 'expanded+skill')

    def test_raw_arm_has_only_the_wish_the_hosting_facts_and_a_smoke_gate(self):
        with tempfile.TemporaryDirectory() as out:
            expand.expand('date', 'ask her out', out, Client([]), Remote(''), raw=True)
            task = json.loads((Path(out) / 'task' / 'task.json').read_text())
            gate = (Path(out) / 'tests' / 'test_app.py').read_text()
        self.assertTrue(task['objective'].startswith('ask her out'))
        self.assertIn('Hosting facts', task['objective'])
        self.assertIn('test_page_loads_without_errors', gate)


class StaticCheckTests(unittest.TestCase):
    def check(self, files):
        with tempfile.TemporaryDirectory() as root:
            for name, text in files.items():
                (Path(root) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(root) / name).write_text(text)
            return subprocess.run([sys.executable, '-I', str(Path(expand.HERE) / 'static_check.py')], cwd=root,
                                  capture_output=True, text=True).returncode

    def test_a_clean_app_passes_and_policy_breaks_fail(self):
        good = {'index.html': '<script src="app.js"></script><a href="https://example.org/">a link</a>', 'app.js': 'x()', 'README.md': '# x'}
        self.assertEqual(self.check(good), 0)
        for label, change in {'inline': {'index.html': '<script>x()</script>'}, 'handler': {'index.html': '<b onclick="x()">'},
                              'cdn': {'app.js': 'import x from "https://cdn.x/y.js"'}, 'server': {'server.py': 'x'},
                              'font': {'style.css': '@import url("https://fonts.x/y")'}, 'eval': {'app.js': 'eval(s)'},
                              'socket': {'app.js': 'new WebSocket(u)'}, 'dynamic': {'app.js': 'import("https://x/y.js")'},
                              'jsurl': {'index.html': '<a href="javascript:x()">x</a>'}, 'css': {'index.html': '<link rel="stylesheet" href="https://cdn/x.css">'}}.items():
            with self.subTest(label):
                self.assertNotEqual(self.check(dict(good, **change)), 0)


if __name__ == '__main__':
    unittest.main()
