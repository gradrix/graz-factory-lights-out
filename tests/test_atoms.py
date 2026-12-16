"""Atoms (gflo/atoms.py): a planner-written failing test is the step's specification for the local coder."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from gflo import atoms

ROOT = Path(__file__).resolve().parents[1]


class RunSandbox:
    """Runs commands for real in the workspace (no container): pytest's real outcomes decide."""
    def __init__(self):
        self.commands = []

    def execute(self, workspace, command, **kwargs):
        self.commands.append(command)
        command = [sys.executable if part == 'python' else part for part in command]
        command = [part.replace('/workspace/', str(workspace) + '/') for part in command]
        done = subprocess.run(command, cwd=workspace, capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        return {'exit_code': done.returncode, 'output': done.stdout + done.stderr, 'timed_out': False}

    def cleanup(self, workspace):
        pass


def atom(**changes):
    value = {'id': 'double', 'behaviour': 'calc.double(n) returns twice n.', 'test_path': 'tests/atoms/test_double.py',
             'test_code': 'from calc import double\n\ndef test_double():\n    assert double(3) == 6\n',
             'files': ['calc.py'], 'read': ['README.md'], 'max_lines': 5}
    value.update(changes)
    return value


class TestPreflight(unittest.TestCase):
    def test_planner_cannot_drop_unrelated_assertions_during_a_test_update(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name)
        (repo / 'tests').mkdir()
        path = 'tests/test_calc.py'
        original = ('class TestCases:\n    async def test_sequence(self):\n'
                    '        assert first()\n        assert last()\n'
                    'def test_other():\n    helper()\n')
        (repo / path).write_text(original)
        def problem(content):
            return atoms.check_atom(atom(update_tests={path: content}), repo)
        self.assertIsNone(problem(original.replace('first()', 'first() == 1')))
        self.assertIn('TestCases.test_sequence', problem(original.replace('        assert first()\n', '')
                                                        + '    assert another()\n'))
        self.assertIn('test_other', problem(original.split('def test_other')[0]))
        self.assertIn('cannot compare', problem('def test_('))

    def test_large_plans_and_tests_keep_their_content(self):
        big = atom(behaviour='contract '*600, max_lines=900,
                   test_code='def test_example(): assert True\n#'+'x'*50000)
        self.assertIsNone(atoms.check_atom(big))
        self.assertIsNone(atoms.check_atom(atom(behaviour='Fix API')))
        self.assertIn('behaviour',atoms.check_atom(atom(behaviour=' ')))
        self.assertIn('bytes',atoms.check_atom(atom(test_code=big['test_code']+'é'*atoms.FILE_BYTES)))
        self.assertIn(str(atoms.FILE_BYTES),atoms.PLAN)

    def test_invalid_python_before_coding(self):
        for body in ('assert (', 'break'):
            self.assertIn('syntax', atoms.check_atom(atom(test_code='def test_fixture():\n    '+body)))

    def test_valid_programs_are_not_rejected_by_source_patterns(self):
        # Trusted regression examples only. Generated tests only run inside the sandbox.
        examples = [
            'from unittest.mock import Mock\ndef test_timer():\n'
            '    sys = Mock()\n    sys.setswitchinterval(0)\n    sys.setswitchinterval.assert_called_once_with(0)',
            'def test_keys():\n    key = []\n    key, value = ("a", 1)\n    assert {key} == {"a"}',
            'def test_optional():\n    assert "plugin" not in vars() or plugin.enabled',
        ]
        for code in examples:
            with self.subTest(code=code):
                scope = {}
                exec(code, scope)
                next(fn for name, fn in scope.items() if name.startswith('test_'))()
                self.assertIsNone(atoms.check_atom(atom(test_code=code)))

    def test_import_of_feature_to_be_built_is_allowed(self):
        self.assertIsNone(atoms.check_atom(atom()))


@unittest.skipUnless(importlib.util.find_spec('pytest'), 'pytest needed: the red and green runs are real')
class AtomTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / 'repo'
        (self.repo / 'tests').mkdir(parents=True)
        (self.repo / 'calc.py').write_text('def half(n):\n    return n / 2\n')
        (self.repo / 'README.md').write_text('A calculator.\n')
        (self.repo / 'tests' / 'test_calc.py').write_text('from calc import half\n\ndef test_half():\n    assert half(4) == 2\n\n'
                                                           'def test_broken_before():\n    assert False\n')
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'base')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def test_malformed_atoms_are_refused_with_the_reason(self):
        self.assertIsNone(atoms.check_atom(atom(), self.repo))
        for change, reason in (({'id': 'Bad Id'}, 'id'), ({'behaviour': ' '}, 'behaviour'),
                               ({'test_path': 'calc_test.py'}, 'test_path'), ({'test_path': 'tests/test_calc.py'}, 'exists already'),
                               ({'test_code': 'assert True'}, 'test_code'), ({'files': []}, 'files'),
                               ({'files': ['a.py', 'b.py', 'c.py', 'd.py']}, 'files'), ({'files': ['../etc/x']}, 'files'),
                               ({'files': ['tests/test_calc.py']}, 'test files'), ({'max_lines': 0}, 'max_lines'),
                               ({'max_lines': '5'}, 'max_lines')):
            with self.subTest(change):
                self.assertIn(reason, atoms.check_atom(atom(**change), self.repo))
        self.assertIsNone(atoms.check_atom(atom(id='snake_case_id'), self.repo))
        self.assertIn('unique', atoms.check_atoms({'atoms': [atom(), atom()]}))
        self.assertIn('nonempty', atoms.check_atoms({'atoms': []}))

    def test_an_atom_becomes_a_task_whose_acceptance_needs_its_own_test_to_pass(self):
        result = atoms.build(self.repo, atom(), self.root / 'task', RunSandbox())
        self.assertEqual((result['atom_tests'], result['failing_on_base']), (1, 1))
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'atom test: double')  # the red test is committed
        self.assertEqual(self.git('status', '--porcelain'), '')
        task = json.loads((self.root / 'task' / 'task.json').read_text())
        acceptance = self.root / 'task' / 'acceptance'
        tolerated = json.loads((acceptance / 'baseline_failures.json').read_text())
        self.assertEqual(tolerated, ['tests.test_calc::test_broken_before'])  # the atom's own failure is not tolerated
        self.assertFalse(task['review_required'])  # the test is the specification
        self.assertEqual((task['max_attempts'], task['max_turns']), (2, 20))
        self.assertEqual(task['checks'][0], ['python', '/acceptance/guard.py'])
        self.assertEqual(task['atom'], {'id': 'double', 'test_path': 'tests/atoms/test_double.py', 'files': ['calc.py'], 'max_lines': 5})
        for text in ('calc.double(n) returns twice n.', 'assert double(3) == 6', '--- calc.py ---\ndef half(n):',
                     '--- README.md ---\nA calculator.', 'Change only these files (create them if they do not exist): calc.py'):
            self.assertIn(text, task['objective'])
        brief = task['objective'][:task['atom_brief_chars']]
        self.assertIn('assert double(3) == 6', brief)
        self.assertNotIn('--- calc.py ---', brief)
        # the acceptance recipe, run for real: red now, green once the behaviour exists
        def check():
            script = (acceptance / 'check.py').read_text().replace('/acceptance/', str(acceptance) + '/').replace(
                '/tmp/acceptance-junit.xml', str(self.root / 'junit.xml'))
            return subprocess.run([sys.executable, '-c', script, '-q', '-p', 'no:cacheprovider', 'tests'], cwd=self.repo,
                                  capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        self.assertNotEqual(check().returncode, 0)
        (self.repo / 'calc.py').write_text('def half(n):\n    return n / 2\n\ndef double(n):\n    return 2 * n\n')
        self.assertEqual(check().returncode, 0, check().stdout)

    def test_a_test_that_already_passes_specifies_nothing_and_leaves_the_repo_clean(self):
        passing = atom(test_code='from calc import half\n\ndef test_half_again():\n    assert half(2) == 1\n')
        with self.assertRaisesRegex(ValueError, 'passes before any change'):
            atoms.build(self.repo, passing, self.root / 'task', RunSandbox())
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')

    def test_the_guard_refuses_a_changed_test_file(self):
        atoms.build(self.repo, atom(), self.root / 'task', RunSandbox())
        acceptance = self.root / 'task' / 'acceptance'
        script = (acceptance / 'guard.py').read_text().replace('/acceptance/', str(acceptance) + '/').replace("'/workspace'", repr(str(self.repo)))
        run = lambda: subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
        self.assertEqual(run().returncode, 0, run().stderr)
        (self.repo / 'tests' / 'atoms' / 'test_double.py').write_text('def test_double():\n    pass\n')
        self.assertIn('must stay as given', run().stderr)

    def test_a_behaviour_change_brings_the_planner_s_update_of_the_tests_it_supersedes(self):
        # control-plane plan 2026-12-13: existing tests encoded behaviour the goal replaced, and the coder may not edit tests
        (self.repo / 'tests' / 'test_calc.py').write_text('from calc import half\n\ndef test_half():\n    assert half(5) == 2.5\n')
        self.git('-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qam', 'old behaviour pinned')
        change = atom(id='integer_half', behaviour='calc.half(n) divides with floor division.', test_path='tests/atoms/test_floor.py',
                      test_code='from calc import half\n\ndef test_floor():\n    assert half(5) == 2\n',
                      update_tests={'tests/test_calc.py': 'from calc import half\n\ndef test_half():\n    assert half(4) == 2\n'})
        self.assertIsNone(atoms.check_atom(change, self.repo))
        self.assertIn('does not exist', atoms.check_atom(dict(change, update_tests={'tests/test_none.py': 'x'}), self.repo))
        self.assertIn('update_tests', atoms.check_atom(dict(change, update_tests={'calc.py': 'x'}), self.repo))
        atoms.build(self.repo, change, self.root / 'task', RunSandbox())
        self.assertEqual(self.git('show', '--stat', '--format=%s', 'HEAD').split('\n')[0], 'atom test: integer_half')
        self.assertIn('assert half(4) == 2', (self.repo / 'tests' / 'test_calc.py').read_text())  # committed with the test
        task = json.loads((self.root / 'task' / 'task.json').read_text())
        self.assertEqual(task['test_command'][-2:], ['tests/atoms/test_floor.py', 'tests/test_calc.py'])
        guarded = json.loads((self.root / 'task' / 'acceptance' / 'atom.json').read_text())['files']
        self.assertEqual(sorted(guarded), ['tests/atoms/test_floor.py', 'tests/test_calc.py'])

    def test_growth_counts_code_and_tests_apart(self):
        base = self.git('rev-parse', 'HEAD')
        (self.repo / 'calc.py').write_text('def half(n):\n    return n // 2\n\ndef double(n):\n    return 2 * n\n')
        (self.repo / 'tests' / 'test_more.py').write_text('def test_x():\n    pass\n')
        self.git('add', '.')
        self.git('-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'more')
        self.assertEqual(atoms.growth(self.repo, base, 'HEAD'), {'code_added': 4, 'code_removed': 1, 'test_added': 2, 'test_removed': 0})


if __name__ == '__main__':
    unittest.main()


class PlanTests(unittest.TestCase):
    def test_the_plan_is_read_from_a_fenced_block_or_the_whole_answer(self):
        self.assertEqual(atoms.parse_plan('Here:\n```json\n{"atoms": []}\n```\n'), {'atoms': []})
        self.assertEqual(atoms.parse_plan('{"atoms": [1]}'), {'atoms': [1]})
        self.assertEqual(atoms.parse_plan('The plan is {"atoms": [2]} as asked.'), {'atoms': [2]})
        with self.assertRaises(ValueError):
            atoms.parse_plan('no plan')

    def test_atoms_become_queue_steps_that_carry_their_test(self):
        spec = atoms.queue_spec({'atoms': [atom()]}, 'repo', pytest_args='-m "not slow" tests')
        self.assertEqual(spec['steps'], [{'id': 'double', 'objective': 'calc.double(n) returns twice n.', 'atom': atom()}])
        self.assertEqual((spec['repo'], spec['pytest_args']), ('repo', '-m "not slow" tests'))

    def test_a_malformed_plan_is_asked_again_once_with_its_problem(self):
        spec = importlib.util.spec_from_file_location('factory_atoms', ROOT / 'ops' / 'factory' / 'atoms.py')
        planner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(planner)
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo'
            repo.mkdir()
            answers = iter(['{"atoms": [{"id": "Bad"}]}', '```json\n' + json.dumps({'atoms': [atom()]}) + '\n```'])
            prompts = []
            def box(command, **kwargs):
                prompts.append(Path(command[3]).read_text())
                Path(command[4]).write_text(next(answers))
                return subprocess.CompletedProcess(command, 0, '', '')
            answer = planner.plan(repo, 'Add double.', Path(directory) / 'plan.json', run=box)
            self.assertEqual(answer['atoms'][0]['id'], 'double')
            self.assertEqual(json.loads((Path(directory) / 'plan.json').read_text()), answer)
            self.assertIn('The goal:\n\nAdd double.', prompts[0])
            self.assertIn('was not usable: id:', prompts[1])
            answers = iter(['nothing', 'still nothing'])
            with self.assertRaisesRegex(RuntimeError, 'no usable atoms'):
                planner.plan(repo, 'Add double.', Path(directory) / 'plan2.json', run=box)
