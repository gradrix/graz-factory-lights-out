"""The local specialists see separate inputs and have no authority to deploy."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'ops/factory'))
import engine
import team
import modes
from gflo.hosted import client_for


class TeamTests(unittest.TestCase):
    def test_parallel_research_and_design_are_independent_and_resumable(self):
        from threading import Barrier
        barrier = Barrier(2, timeout=4)
        def answer(client, local, system, text, check, phase):
            barrier.wait()
            if phase == 'documentation research':
                return dict(notes='research only')
            self.assertEqual(text, 'Read python.json')
            return dict(probe='assert True')
        config = dict(self.config, parallel_specialists=True)
        with patch.object(team.public_docs, 'lookup', return_value={}), \
                patch.object(team.engine, 'ask_json', side_effect=answer) as ask, \
                patch.object(team.gpu_turn, 'safe_point') as checkpoint:
            for _ in range(2):
                team.specialists(config, self.registry, lambda *_: Mock(), self.record, 'Read python.json')
            self.assertEqual(ask.call_count, 2)
            checkpoint.assert_called_once_with(strict=True)
        self.assertEqual(self.record.data['research']['notes'], 'research only')

    def test_tight_context_keeps_answer_space_and_reports_only_counts(self):
        client = client_for('coder', dict(model='q', endpoint='http://127.0.0.1',
                                         use_server_context=True, reasoning='high'))
        client._request = Mock(return_value=dict(count=523632, max_model_len=524288))
        body = client.chat_body([dict(role='user', content='private')], [])
        self.assertEqual(client.fit_context(body), dict(context_limit=524288, prompt_tokens=523632, reply_room=400))
        self.assertEqual((body['max_tokens'], body['thinking_budget_tokens'], body['thinking_token_budget']),
                         (400, 300, 300))
        client._request.return_value['count'] = 524031
        with self.assertRaisesRegex(ValueError, 'reasoning'):
            client.fit_context(body)

    def test_controlled_design_retries_once_and_rechecks_saved_design(self):
        client = Mock()
        def answer(probe):
            return dict(choices=[dict(message=dict(content=json.dumps(dict(probe=probe))))])
        client.request.side_effect = [answer('assert False'), answer('assert True')]
        control = Mock(side_effect=['invalid fixture', None, 'changed fixture'])
        args = (self.config, self.registry, lambda *_: client, self.record, 'Check public API')
        team.specialists(*args, probe_control=control)
        self.assertEqual(self.record.data['test_design']['probe'], 'assert True')
        self.assertEqual([x['problem'] for x in self.record.data['probe_controls']], ['invalid fixture', None])
        self.assertEqual(client.request.call_count, 2)
        self.assertIn('invalid fixture', client.request.call_args.args[1]['messages'][-1]['content'])
        with self.assertRaises(engine.EngineError):
            team.specialists(*args, probe_control=control)
        self.assertEqual(client.request.call_count, 2)

    def test_empty_or_repeatedly_bad_design_never_qualifies(self):
        client = Mock()
        client.request.side_effect = [
            dict(choices=[dict(message=dict(content=json.dumps(dict(probe=probe))))])
            for probe in ('', 'assert True')]
        control = Mock(return_value='also passed seed')
        with self.assertRaises(engine.EngineError):
            team.specialists(self.config, self.registry, lambda *_: client, self.record,
                             'Check public API', probe_control=control)
        control.assert_called_once_with('assert True')
        self.assertNotIn('test_design', self.record.data)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.record = engine.Record(tmp.name)
        self.registry = {'models':{'q':{'reasoning':'high'}}}
        self.config = dict(model='q', specialists=True, public_docs=True,
                           role_thinking_budget=dict(test_designer=4096))

    def test_isolated_design_and_restart(self):
        clients = {}
        def create(role, config):
            self.assertNotIn(role, clients)
            client = clients[role] = Mock()
            result = dict(notes='only the planner sees this') if role=='researcher' else dict(probe='assert 1')
            client.request.return_value = dict(choices=[dict(message=dict(content=json.dumps(result)))])
            return client

        with patch.object(team.public_docs,'lookup',return_value=dict(source='url',untrusted_text='untrusted')) as lookup:
            for _ in range(2):
                team.specialists(self.config,self.registry,create,self.record,'Read python.json')
            lookup.assert_called_once()
        tester = clients['test_designer'].request.call_args.args[1]
        self.assertEqual(tester['messages'][-1]['content'],'Read python.json')
        self.assertEqual(tester['thinking_token_budget'],4096)
        self.assertGreater(tester['max_tokens'],4096)
        self.assertNotIn('only the planner',str(tester))

    def test_no_hosted_specialists_or_invalid_caps(self):
        with self.assertRaises(ValueError):
            team.specialists(dict(self.config,mode='hybrid'),self.registry,Mock(),self.record,'test')
        with self.assertRaises(modes.ModeError):
            modes.role_config(dict(self.config,role_thinking_budget={'qa':-1}),self.registry,'qa')

    def test_malformed_and_empty_probes(self):
        for value in (None, {}, {'probe':'if'}, {'probe':'print(1)'}, {'probe':'x'*13000}):
            self.assertTrue(team.check_probe(value))
        self.assertIsNone(team.check_probe(dict(probe='')))
        self.assertIsNone(team.check_probe(dict(probe='assert True\n#'+'x'*18000)))
        self.assertTrue(team.check_probe(dict(probe='assert True\n#'+'x'*team.FILE_BYTES)))
        self.record.save('test_design',dict(probe=''))
        self.assertIn('skipped',team.integration(self.record,self.config,'.','abc'))

    def test_fresh_results_bound_to_commit_and_probe(self):
        self.record.save('test_design',dict(probe='assert False'))
        with patch.object(team,'Sandbox') as sandbox:
            def execute(work, cmd, *, acceptance, timeout, readonly):
                self.assertTrue(readonly)
                self.assertEqual([p.name for p in Path(acceptance).iterdir()],['probe.py'])
                self.assertIn('/acceptance/probe.py',str(cmd))
                return dict(output='bad',exit_code=1,timed_out=False)
            sandbox.return_value.execute.side_effect = execute
            for head in ['a','a','b']:
                self.assertFalse(team.integration(self.record,self.config,'.',head)['passed'])
            self.assertEqual(sandbox.call_count,2)
            self.record.save('test_design',dict(probe='assert 0'))
            team.integration(self.record,self.config,'.','b')
            self.assertEqual(sandbox.call_count,3)

    def test_release_refuses_stale_or_edited_evidence(self):
        import hashlib
        item = dict(id='A1',criterion='one')
        record = dict(final=dict(commit='abc',decision='accept',summary='ok',criteria=[dict(item,met=True,evidence='test')]),
                      verification=dict(commit='abc',criteria=[item]),
                      test_design=dict(probe='assert x'),
                      integration_test=dict(commit='abc',passed=True,digest=hashlib.sha256(b'assert x').hexdigest()))
        self.assertEqual(team.release_check(record,'abc'),'verified')
        with self.assertRaises(ValueError):
            team.release_check(record,'def')
        record['test_design']['probe'] = 'assert y'
        with self.assertRaises(ValueError):
            team.release_check(record,'abc')

    def test_server_context_tracks_window_and_counts_tools(self):
        client = client_for('coder',dict(model='q',endpoint='http://127.0.0.1',use_server_context=True))
        body = dict(model='q',tools=[{'name':'check'}],messages=[],max_tokens=8192)
        for limit in (262144,524288):
            client._request = Mock(return_value=dict(count=10000,max_model_len=limit))
            client.fit_context(body)
            self.assertEqual(body['max_tokens'],limit-10000-256)
            self.assertEqual(client._request.call_args.args[1]['tools'],body['tools'])
        client._request.return_value = dict(count=262140,max_model_len=262144)
        with self.assertRaises(ValueError):
            client.fit_context(body)

    def test_review_needs_real_line_and_is_cached(self):
        client = Mock()
        replies = [dict(contradiction=True,line=line,reason='same ID twice') for line in ('invented','assert new')]
        client.request.side_effect = [dict(choices=[dict(message=dict(content=json.dumps(r)))]) for r in replies]
        current = dict(queue='queue-r3',atoms=[dict(id='x',test_code='    assert new')])
        for _ in range(2):
            result = team.review_test(self.config,self.registry,lambda *a:client,self.record,
                                      'repeat must be replayed',current,dict(atom='x'))
            self.assertEqual(result['line'],'assert new')
        self.assertEqual(client.request.call_count,2)

    def test_attempt_feedback_survives_later_failure(self):
        for i in [1,2]:
            path = self.record.out/'abc'/'attempts'/str(i)
            path.mkdir(parents=True)
            (path/'worker.json').write_text(json.dumps(dict(summary='first' if i==1 else '')))
        self.assertEqual(team.diagnoses(self.record.out,'abc'),['first'])

    def test_diagnosis_rejects_invented_lines_and_reuses_same_evidence(self):
        client = Mock()
        self.record.save('base','original')
        probe = dict(commit='candidate',digest='probe')
        client.request.side_effect = [dict(choices=[dict(message=dict(content=json.dumps(
            dict(kind='implementation',line=line,reason='missing return'))))])
            for line in ['invented','return None']]
        with patch.object(engine,'patch_view',return_value=('+++ b/src.py\n+return None',[])):
            for _ in range(2):
                review = team.diagnose_integration(self.config,self.registry,lambda *a:client,
                                                   self.record,'task','.',probe)
                self.assertEqual(review['line'],'return None')
            timeout = team.diagnose_integration(self.config,self.registry,lambda *a:client,
                                                self.record,'task','.',dict(probe,digest='other',timed_out=True))
            self.assertEqual(timeout['kind'],'timeout')
        self.assertEqual(client.request.call_count,2)

    def test_cost_attribution(self):
        path = self.record.out/'ledger.json'
        client = client_for('planner',dict(model='q',budget_file=str(path),budget_attempt='abc',endpoint='http://127.0.0.1'))
        client._request = Mock(return_value=dict(usage={'total_tokens':15}))
        client.request('/v1/chat/completions',{'model':'q'})
        row, = json.loads(path.read_text())['calls']
        self.assertEqual((row['role'],row['attempt'],row['usage']['total_tokens']),('planner','abc',15))
