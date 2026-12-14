import json
from pathlib import Path
import tempfile
import unittest
from gflo.budget import Budget, BudgetExceeded
from gflo.hosted import HostedClient


class BudgetTests(unittest.TestCase):
    def test_restart_counts_failed_invocations_and_preserves_unknown_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.json'
            first = Budget(path, max_calls=1, seconds=100)
            call = first.reserve('codex:hosted')
            first.finish(call, None, 'transport failed')
            with self.assertRaises(BudgetExceeded):
                Budget(path, max_calls=99, seconds=999).reserve('codex:other')
            Budget(path, max_calls=99, seconds=999).reserve('local')  # local calls are never refused
            data = json.loads(path.read_text())
            self.assertIsNone(data['calls'][0]['usage'])
            self.assertEqual(data['max_calls'], 1)

    def test_hosted_response_uses_transport_and_retains_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {'mode':'hybrid', 'model': 'codex:test', 'budget_file': str(Path(tmp) / 'budget.json')}
            seen = []
            def launch(prompt, workspace, out, **kwargs):
                seen.append((prompt, workspace, kwargs))
                return {'text': '{"decision":"pass"}', 'usage': {'input_tokens': 9}, 'status': 'done'}
            response = HostedClient(config, launcher=launch).request('/v1/chat/completions',
                {'mode':'hybrid', 'model': 'codex:test', 'messages': [{'role':'user','content':'Assess'}]})
            self.assertEqual(json.loads(response['choices'][0]['message']['content'])['decision'], 'pass')
            self.assertTrue(seen[0][2]['readonly'])
            self.assertEqual(json.loads(Path(config['budget_file']).read_text())['calls'][0]['usage']['input_tokens'], 9)

    def test_deadline_interrupts_controller_work_and_survives_restart(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.json'
            budget = Budget(path, seconds=.03)
            with self.assertRaises(BudgetExceeded), budget.deadline():
                time.sleep(2)
            with self.assertRaises(BudgetExceeded):
                Budget(path, seconds=100).remaining()

    def test_time_the_gpu_lease_spent_paused_does_not_count_against_the_deadline(self):
        import time
        from unittest import mock
        from gflo import gpu_turn
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.json'
            budget = Budget(path, seconds=.2, attempt='o-r-1/100')
            windows = []
            def paused(start, end):
                windows.append((start, end))
                return 0.6 if end - start > .1 else 0.0  # the job gives the GPU away for 0.6 s after 0.1 s
            with mock.patch.object(gpu_turn, 'paused_between', paused):
                started = time.monotonic()
                with budget.deadline():  # the timer is set for 0.2 s, before the pause
                    time.sleep(.4)  # it fires at 0.2 s, sees the pause and waits on instead of interrupting
                self.assertGreaterEqual(time.monotonic() - started, .4)
                self.assertGreater(budget.remaining(), .2)  # 0.4 s of wall time, 0.6 s of it paused
                with self.assertRaises(BudgetExceeded), budget.deadline():
                    time.sleep(2)  # the extension is spent too: interrupted
            self.assertLess(windows[0][1] - windows[0][0], .05)  # measured from the attempt's start
            with mock.patch.object(gpu_turn, 'paused_between', lambda start, end: 0.0):
                with self.assertRaises(BudgetExceeded):
                    budget.remaining()  # no pause, no extension

    def test_each_attempt_has_its_own_deadline_and_attempts_share_the_call_cap(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.json'
            first = Budget(path, max_calls=3, seconds=.03, attempt='o-r-1/100')
            first.reserve('local-m')
            time.sleep(.05)
            with self.assertRaises(BudgetExceeded):
                first.remaining()  # the first attempt ran out of time
            second = Budget(path, max_calls=3, seconds=100, attempt='o-r-1/200')
            self.assertGreater(second.remaining(), 50)  # a retry gets its own time
            second.reserve('codex:m'); second.reserve('codex:m'); second.reserve('codex:m')
            with self.assertRaisesRegex(BudgetExceeded, 'invocation'):
                second.reserve('codex:m')  # but not more hosted calls: the cap is shared by the attempts
            for _ in range(5):
                second.reserve('qwen-local')  # local calls are recorded, never refused
            with self.assertRaises(BudgetExceeded):
                Budget(path, seconds=100, attempt='o-r-1/100').remaining()  # a resumed attempt keeps its deadline
            config = {'budget_file': str(path), 'budget_attempt': 'o-r-1/300', 'request_budget': {'seconds': 100}}
            self.assertGreater(Budget.from_config(config).remaining(), 50)

    def test_http_and_hosted_review_share_budget(self):
        from gflo.worker import ModelWorker
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            config = {'model':'local', 'endpoint':'http://127.0.0.1:18000',
                      'budget_file':str(Path(tmp)/'budget.json'), 'request_budget':{'max_calls':2}}
            worker = ModelWorker(config, None)
            with patch.object(worker, '_request', return_value={'usage':{'total_tokens':4}}):
                worker.request('/v1/chat/completions', {'model':'local'})
            def launch(*args, **kwargs):
                return {'text':'{}', 'usage':None, 'status':'done'}
            hosted = HostedClient(dict(config, mode='hybrid', model='codex:test'), launcher=launch)
            hosted.request('/v1/chat/completions', {'model':'codex:test', 'messages':[]})
            hosted.request('/v1/chat/completions', {'model':'codex:test', 'messages':[]})
            with self.assertRaises(BudgetExceeded):
                hosted.request('/v1/chat/completions', {'model':'codex:test', 'messages':[]})
            with patch.object(worker, '_request', return_value={'usage':{'total_tokens':4}}):
                worker.request('/v1/chat/completions', {'model':'local'})  # the shared ledger never stops local calls
            data = json.loads(Path(config['budget_file']).read_text())
            self.assertEqual([c['model'] for c in data['calls']], ['local','codex:test','codex:test','local'])
            self.assertIsNone(data['calls'][1]['usage'])

    def test_codex_worker_leaves_acceptance_to_factory_and_preserves_frozen_environment(self):
        from gflo.hosted import CodexWorker
        from types import SimpleNamespace
        seen = []
        sandbox = SimpleNamespace(cleanup=lambda path: seen.append('cleanup'),
                                  environment=SimpleNamespace(image='frozen-image', dependencies='/frozen/deps'))
        def launcher(prompt, workspace, out, **kwargs):
            seen.append(kwargs)
            (Path(workspace)/'candidate.txt').write_text('candidate')
            return {'text':'completed', 'usage':None, 'status':'done'}
        with tempfile.TemporaryDirectory() as tmp:
            worker = CodexWorker({'mode':'frontier-only', 'model':'codex:test'}, sandbox, launcher=launcher)
            result = worker(tmp, {'objective':'Implement a change', 'checks':[['test']]}, None, 1)
            self.assertNotIn('accepted', result)
            self.assertEqual(seen[0], 'cleanup')
            self.assertFalse(seen[1]['readonly'])
            self.assertEqual(seen[1]['image'], 'frozen-image')
            self.assertEqual(seen[1]['dependencies'], '/frozen/deps')

    def test_hosted_worker_requests_named_diagnostics_without_network_authority(self):
        from gflo.hosted import CodexWorker
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        diagnostics = SimpleNamespace(targets={'released-app': {'description': 'https operation'}},
                                      probe=Mock(return_value={'passed': False, 'error_category': 'auth'}))
        replies = iter(['{"diagnose":"http://169.254.169.254/"}', '{"diagnose":"released-app"}', 'Implemented and tested'])
        prompts = []
        def launcher(prompt, *args, **kwargs):
            prompts.append(prompt)
            return {'text': next(replies), 'usage': {'input_tokens': 10, 'output_tokens': 2}, 'status': 'done'}
        sandbox = SimpleNamespace(cleanup=lambda path: None, environment=None)
        with tempfile.TemporaryDirectory() as directory, patch('gflo.worker.diagnostic_registry', return_value=diagnostics):
            worker = CodexWorker({'mode': 'frontier-only', 'model': 'codex:test'}, sandbox, launcher=launcher)
            result = worker(directory, {'objective': 'Fix the operation', 'checks': []}, None, 1)
        self.assertEqual(diagnostics.probe.call_count, 1)
        self.assertEqual(diagnostics.probe.call_args.args, ('released-app',))
        self.assertEqual(result['usage'], {'input_tokens': 30, 'output_tokens': 6})
        self.assertEqual(len(result['diagnostics']), 2)
        self.assertIn('unknown diagnostic target ID', prompts[1])
        self.assertIn('auth', prompts[2])
        self.assertNotIn('accepted', result)

    def test_budget_under_model_mount_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = HostedClient({'mode':'hybrid', 'model':'codex:test', 'budget_file':str(Path(tmp)/'budget.json')})
            with self.assertRaisesRegex(ValueError, 'outside'):
                client.execute('objective', tmp, Path(tmp)/'out')

    def test_local_mode_never_launches_hosted_transport(self):
        with self.assertRaisesRegex(ValueError, 'requires hybrid'):
            HostedClient({'mode':'local', 'model':'codex:test'})

    def test_per_step_review_routes_to_selected_hosted_qa(self):
        from gflo.worker import ModelWorker
        from gflo.review import Reviewer
        from unittest.mock import patch
        worker = ModelWorker({'mode':'hybrid', 'model':'local', 'review_model':'codex:qa',
                              'endpoint':'http://127.0.0.1:18000'}, None)
        verdict = {'decision':'pass', 'findings':[], 'question':''}
        response = {'choices':[{'message':{'content':json.dumps(verdict)}}]}
        with patch.object(HostedClient, 'request', return_value=response) as request:
            self.assertEqual(Reviewer(worker).review_files('change', {'app.py':'pass'})['decision'], 'pass')
            self.assertEqual(request.call_args.args[1]['model'], 'codex:qa')

    def test_interruption_retains_reported_usage_and_unknown_reasoning(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {'mode':'hybrid', 'model':'codex:test', 'budget_file':str(Path(tmp)/'budget.json')}
            out = Path(tmp)/'run'
            def launcher(prompt, workspace, target, **kwargs):
                out.mkdir()
                (out/'events.jsonl').write_text(json.dumps({'type':'turn.completed',
                    'usage':{'input_tokens':7, 'output_tokens':3}})+'\n')
                raise InterruptedError('transport interrupted')
            with tempfile.TemporaryDirectory() as workspace:
                with self.assertRaises(InterruptedError):
                    HostedClient(config, launcher=launcher).execute('task', workspace, out)
            call = json.loads(Path(config['budget_file']).read_text())['calls'][0]
            self.assertEqual(call['status'], 'error')
            self.assertEqual(call['usage']['input_tokens'], 7)
            self.assertIsNone(call['usage']['reasoning_output_tokens'])

    def test_hosted_coder_can_route_a_local_qa_slot_without_cloud_fallback(self):
        from gflo.worker import ModelWorker
        from unittest.mock import patch
        client = HostedClient({'mode':'hybrid', 'model':'codex:coder', 'endpoint':'http://127.0.0.1:18000'})
        with patch.object(ModelWorker, '_request', return_value={'usage':None}) as local:
            client.request('/v1/chat/completions', {'model':'local-qa', 'messages':[]})
            self.assertEqual(local.call_args.args[1]['model'], 'local-qa')

    def test_hosted_launch_marks_cpu_phase_before_start(self):
        from gflo import hosted
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(hosted.gpu_turn, "step_aside") as idle:
            with patch.object(hosted.subprocess, "Popen", side_effect=OSError), self.assertRaises(OSError):
                hosted.launch("hello", tmp, tmp, model="codex:test")
            idle.assert_called_once_with()

    def test_deadline_terminates_hosted_launcher_and_runs_cleanup(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = root/'launcher.sh'
            launcher.write_text('#!/bin/sh\ntrap \'echo cleaned > "$2/cleaned"; exit 130\' TERM\nsleep 30\n')
            launcher.chmod(0o700)
            config = {'mode':'hybrid', 'model':'codex:test', 'budget_file':str(root/'budget.json'),
                      'request_budget':{'seconds':.1}}
            client = HostedClient(config)
            with tempfile.TemporaryDirectory() as workspace:
                with patch('gflo.hosted.LAUNCHER', launcher), self.assertRaises(BudgetExceeded), client.budget.deadline():
                    client.execute('objective', workspace, root/'out')
            self.assertTrue((root/'out/cleaned').exists())
            self.assertEqual(json.loads((root/'budget.json').read_text())['calls'][0]['status'], 'error')
