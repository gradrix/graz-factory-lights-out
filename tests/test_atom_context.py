import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gflo import atom_context
from gflo.pi_atom import AtomWorker, tool


class ContextTest(unittest.TestCase):
    def test_atom_hands_off_without_executing_incomplete_actions(self):
        for case in ('context', 'tokenizer', 'timeout', 'retry_timeout', 'truncated'):
            with self.subTest(case=case):
                worker = AtomWorker(dict(endpoint='http://127.0.0.1', model='fake', worker='scoped',
                                         use_server_context=True), Mock())
                worker._request = Mock(return_value=dict(count=999 if case == 'context' else 1, max_model_len=1000))
                if case == 'tokenizer':
                    worker._request.side_effect = TimeoutError()
                cut = dict(choices=[dict(finish_reason='length', message=dict(content='partial'))])
                worker.request = Mock(side_effect=dict(context=[], tokenizer=[], timeout=[TimeoutError()],
                    retry_timeout=[cut, TimeoutError()], truncated=[cut, cut])[case])
                result = worker(self.root, self.task, None, 1)
                self.assertTrue(result['escalate_blocked'])
                self.assertTrue(result['request_context']['evidence'])
                self.assertEqual(worker.request.call_count, dict(context=0, tokenizer=0, timeout=1, retry_timeout=2, truncated=2)[case])
                self.assertEqual((self.root/'a').read_text(), 'retained change')
                worker.sandbox.execute.assert_not_called()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/'workspace'
        self.root.mkdir()
        (self.root/'lib').write_text('needle\n'*100 + 'tail\n')
        (self.root/'private').write_text('needle secret')
        (self.root/'alias').symlink_to('private')
        (self.root/'guard').write_text('fixed')
        (self.root/'a').write_text('retained change')
        self.task = dict(atom=dict(id='sample',files=['a'],test_path='guard'),
                         atom_read=['lib','alias','new'], objective='goal\nstale copy',
                         atom_brief_chars=5, checks=[], max_turns=8,
                         environment=dict(profile='python-project',runtime='3.12', image='image'))

    def navigate(self, name, **args):
        return atom_context.navigate(self.task, lambda p:tool(self.root,self.task,None,'read',dict(path=p)), name,args)

    def test_scoped_navigation(self):
        result = self.navigate('search',query='needle')
        self.assertEqual(len(result['matches']),20)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['matches'][-1]['line'],20)
        self.assertEqual(self.navigate('search',query='secret')['matches'],[])
        self.assertEqual(self.navigate('search',query='.*')['matches'],[])
        self.assertEqual(self.navigate('lines',path='lib',start=1)['next_line'],81)
        self.assertEqual(self.navigate('lines',path='lib',start=101)['lines'],['tail'])
        for path in ('private','alias','../private','new'):
            self.assertIn('error',self.navigate('lines',path=path,start=1))
        for start in (0,-1,True,'12',None):
            self.assertIn('error',self.navigate('lines',path='lib',start=start))
        (self.root/'lib').write_text('a'*50000)
        self.assertLess(len(str(self.navigate('lines',path='lib',start=1))),1200)

    def test_retry_uses_live_files_and_real_tools(self):
        worker = AtomWorker(dict(endpoint='http://127.0.0.1',model='fake',atom_context=True,
                                 scratch_python=True,worker='pi' if os.getenv('GFLO_TEST_PI') else 'scoped'), Mock())
        def reply(i,name,args):
            call = dict(id=str(i),type='function',function=dict(name=name,arguments=json.dumps(args)))
            return dict(choices=[dict(message=dict(role='assistant',tool_calls=[call]))])
        worker.request = Mock(side_effect=[
            reply(1,'search',dict(query='tail')), reply(2,'lines',dict(path='lib',start=101)),
            reply(3,'edit',dict(path='a',old='change',new='edit')),
            reply(4,'python',dict(code='print(1)')),
            dict(choices=[dict(message=dict(role='assistant',content='done'))])])
        with patch('gflo.pi_atom.scratchpad.execute',return_value=dict(output='1')) as script:
            worker(self.root,self.task,dict(error='previous evidence'),2)
        snapshot = script.call_args.args[1]
        self.assertEqual(snapshot['a'],'retained edit')
        self.assertEqual(set(snapshot),{'a','lib','guard'})
        body = worker.request.call_args.args[1]
        prompt = str(body['messages'])
        for expected in ('retained change','3.12','previous evidence','immutable_test','next_line','tail'):
            self.assertIn(expected,prompt)
        for hidden in ('stale copy','secret','Shell commands','/opt/deps'):
            self.assertNotIn(hidden,prompt)
        self.assertEqual({fn['function']['name'] for fn in body['tools']},
                         {'lines','symbols','search','request_context','python','read','write','edit','check'})

    def test_project_probe_uses_disposable_declared_files_only(self):
        sandbox = Mock()
        def execute(root, argv, **kwargs):
            self.assertEqual(set(p.name for p in Path(root).iterdir()), {'a','lib','guard'})
            self.assertEqual(argv,['/bin/sh','-c','cat a'])
            self.assertEqual(kwargs,dict(readonly=True,timeout=20))
            return dict(output='probe result',exit_code=0,timed_out=False)
        sandbox.execute.side_effect = execute
        worker = AtomWorker(dict(endpoint='http://127.0.0.1',model='fake',atom_context=True,
                                 project_probe=True,worker='pi' if os.getenv('GFLO_TEST_PI') else 'scoped'), sandbox)
        call = dict(id='one',type='function',function=dict(name='project_probe',
                    arguments=json.dumps(dict(script='cat a'))))
        worker.request = Mock(side_effect=[dict(choices=[dict(message=dict(role='assistant',tool_calls=[call]))]),
                                           dict(choices=[dict(message=dict(role='assistant',content='done'))])])
        worker(self.root,self.task,None,1)
        sandbox.execute.assert_called_once()
        self.assertFalse(Path(sandbox.execute.call_args.args[0]).exists())
        self.assertIn('probe result',str(worker.request.call_args.args[1]['messages']))

    def test_request_records_evidence_without_expanding_access(self):
        worker = AtomWorker(dict(endpoint='http://127.0.0.1',model='fake',atom_context=True,
                                 worker='pi' if os.getenv('GFLO_TEST_PI') else 'scoped'), Mock())
        args = dict(need='private',evidence='contract omitted')
        call = dict(id='one',type='function',function=dict(name='request_context',arguments=json.dumps(args)))
        worker.request = Mock(side_effect=[dict(choices=[dict(message=dict(role='assistant',tool_calls=[call]))]),
                                           dict(choices=[dict(message=dict(role='assistant',content='blocked'))])])
        result = worker(self.root,self.task,None,1)
        self.assertEqual(result['request_context'],args)
        self.assertEqual(result['summary'],'blocked')
        worker.config['escalate_blocked'] = True
        worker.request = Mock(return_value=dict(choices=[dict(message=dict(role='assistant',tool_calls=[call]))]))
        result = worker(self.root,self.task,None,2)
        worker.request.assert_called_once()
        self.assertTrue(result['escalate_blocked'])
        self.assertEqual(result['request_context'],args)
        self.assertNotIn('private',atom_context.paths(self.task))
        self.assertNotIn('secret',str(result))
        self.assertIn('error',atom_context.context_request(dict(need='x',evidence='')))

    def test_long_context_report_is_preserved_without_retry(self):
        report = dict(need='conflicting public contracts ' * 24, evidence='trace and assertions ' * 60)
        self.assertEqual(atom_context.context_request(report), dict(request_context=report))
        for bad in (dict(report, grant=True), dict(report, evidence=42), dict(report, need='  ')):
            self.assertIn('error', atom_context.context_request(bad))
