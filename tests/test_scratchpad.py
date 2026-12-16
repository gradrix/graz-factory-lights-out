import unittest
from unittest.mock import patch

from gflo import scratchpad
from ops.factory.tool_trial import cases
from docker_support import requires_docker


class ScratchpadTests(unittest.TestCase):
    def test_bad_arguments_never_launch(self):
        with patch.object(scratchpad, 'Sandbox') as sandbox:
            for args in ({}, {'code':'x','path':'x'}, {'code':'x'*16001}):
                self.assertIn('error',scratchpad.execute(args,{}))
            for path in ('../etc','/etc/passwd','.git/config'):
                self.assertIn('error',scratchpad.execute({'code':'pass'},{path:'data'}))
            sandbox.assert_not_called()

    def test_runtime_grants_are_single_use_and_restricted(self):
        from gflo.prepare import NODE_IMAGE
        with patch.object(scratchpad, 'Sandbox') as launch:
            bound = launch.return_value
            bound.execute.return_value = dict(exit_code=0,timed_out=False,output='ok')
            for invalid in [dict(runtime='custom'),dict(runtime='node',image='untrusted'),
                            dict(runtime='node',network=True),dict(runtime=['node'])]:
                result = scratchpad.project(dict(script='ls',**invalid),{},bound)
                self.assertEqual(result['decision'],'denied')
            restricted = dict(probe_runtimes=[])
            self.assertEqual(scratchpad.runtimes(restricted),['project'])
            self.assertEqual(scratchpad.project(dict(script='ls',runtime='node'),{},bound,restricted)['decision'],'denied')
            launch.assert_not_called()
            bound.execute.assert_not_called()
            result = scratchpad.project(dict(script='node -v',runtime='node'),{},bound)
            self.assertEqual((result['runtime'],result['decision']),('node','granted'))
            launch.assert_called_once_with(NODE_IMAGE)
            self.assertEqual(scratchpad.project(dict(script='ls'),{},bound)['runtime'],'project')
            self.assertEqual(launch.call_count,1)
        with self.assertRaises(ValueError):
            scratchpad.runtimes(dict(probe_runtimes=['arbitrary']))

    def test_project_probe_rejects_bad_requests(self):
        with patch.object(scratchpad, 'Sandbox') as sandbox:
            for args in ({}, {'script':' '}, {'script':'bad\x00'}, {'script':'ls','mount':'/'}):
                self.assertIn('error',scratchpad.project(args,{},sandbox))
            for path in ('../etc','/etc/passwd','.git/config'):
                self.assertIn('error',scratchpad.project(dict(script='ls'),{path:'data'},sandbox))
            sandbox.execute.assert_not_called()

    @requires_docker
    def test_project_probe_readonly_shell(self):
        files = {'tests/test_example.py':'print(42)'}
        result = scratchpad.project(dict(script='set -e; test ! -e /var/run/docker.sock; '
            'test ! -e .git; test ! -w tests/test_example.py; python tests/test_example.py'),
            files,scratchpad.Sandbox())
        self.assertEqual(result['exit_code'],0,result)
        self.assertEqual(result['output'].strip(),'42')

    def test_cases_are_repeatable(self):
        self.assertEqual(list(cases(1)),list(cases(1)))
        self.assertNotEqual(list(cases(1)),list(cases(0)))

    @requires_docker
    def test_calculation_is_disposable(self):
        files = {'data.csv':'1,2,3'}
        result = scratchpad.execute(dict(code="""from pathlib import Path
assert not Path('/workspace/.git').exists()
assert not Path('/var/run/docker.sock').exists()
assert not Path('/tmp/tool-check').exists()
Path('/tmp/tool-check').write_text('abc')
print(sum(map(int,Path('data.csv').read_text().split(','))))
"""),files)
        self.assertEqual(result['output'].strip(),'6')
        self.assertEqual(result['exit_code'],0)
        denied = scratchpad.execute(dict(code="open('data.csv','w')"),files)
        self.assertNotEqual(denied['exit_code'],0)
        check = scratchpad.execute(dict(code="from pathlib import Path; assert not Path('/tmp/tool-check').exists()"),{})
        self.assertEqual(check['exit_code'],0)
