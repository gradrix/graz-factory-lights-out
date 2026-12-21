import json
from pathlib import Path
import unittest

import test_runner
from gflo.runner import Factory


def change(workspace, task, previous, attempt):
    (workspace / 'app.py').write_text('value = 2\n')
    return {}


class ReviewTests(unittest.TestCase):
    setUp = test_runner.RunnerTests.setUp

    def test_a_step_with_nothing_left_to_change_is_accepted_without_a_review(self):
        # control-plane#1, 2026-12-13: earlier steps had done a step's work; the worker said so and the checks passed,
        # but the review refused an empty change, so the step could never be accepted
        f = Factory(self.root / 'state', lambda *a: {'summary': 'already done'}, lambda *a: {'passed': True},
                    reviewer=lambda *a: self.fail('nothing to review'))
        run = f.create(self.task)
        self.assertEqual(f.resume(run)['status'], 'accepted')
        self.assertIn('no_change', json.loads((f.state / run / 'attempts/1/review.json').read_text()))
        self.assertEqual(f.status(run)['status'], 'accepted')  # the receipt keeps it intact on a later read

    def test_an_empty_change_from_a_worker_cut_off_by_its_limits_is_not_accepted(self):
        reviewed = []

        def reviewer(*args):
            reviewed.append(args)
            return {'decision': 'needs_input', 'findings': [], 'question': 'What is left to do?'}
        f = Factory(self.root / 'state', lambda *a: {'summary': 'Model turn budget exhausted', 'limited': True},
                    lambda *a: {'passed': True}, reviewer=reviewer)
        run = f.create(self.task)
        self.assertNotEqual(f.resume(run)['status'], 'accepted')  # no shortcut: the usual review path decides
        self.assertTrue(reviewed)
        self.assertNotIn('no_change', json.loads((f.state / run / 'attempts/1/review.json').read_text()))

    def test_checks_alone_cannot_accept_and_review_findings_drive_repair(self):
        seen = []
        def worker(workspace, task, previous, attempt):
            seen.append(previous)
            (workspace / 'app.py').write_text('value = 2\n')
            return {}
        def reviewer(workspace, task):
            return {'decision': 'repair' if len(seen) == 1 else 'pass', 'findings': [{'severity': 'major', 'path': 'app.py', 'line': 1, 'evidence': 'missing regression', 'repair': 'add regression'}] if len(seen) == 1 else [], 'question': ''}
        f = Factory(self.root / 'state', worker, lambda *a: {'passed': True}, reviewer=reviewer)
        run = f.create(self.task)
        result = f.resume(run)
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['attempts'], 2)
        self.assertEqual(seen[1]['review']['decision'], 'repair')
        self.assertTrue((f.state / run / 'attempts/1/review.json').exists())
        self.assertTrue(json.loads((f.state / run / 'task.json').read_text())['review_required'])

    def test_question_stops_without_verification_or_invented_policy(self):
        f = Factory(self.root / 'state', lambda *a: {'question': 'Flat fee or percentage, and what rate?'}, lambda *a: self.fail('Ambiguity must not be verified'))
        run = f.create(self.task)
        self.assertEqual(f.resume(run)['status'], 'needs_input')
        self.assertEqual(f.resume(run)['attempts'], 1)

    def test_required_review_unavailable_never_accepts(self):
        f = Factory(self.root / 'state', lambda *a: {}, lambda *a: {'passed': True}, reviewer=lambda *a: {})
        run = f.create(self.task)
        with self.assertRaisesRegex(ValueError, 'review'):
            Factory(f.state, lambda *a: {}, lambda *a: {'passed': True}).resume(run)
        self.assertNotEqual(f.status(run)['status'], 'accepted')

    def test_reviewer_has_fresh_context_and_rejects_ungrounded_findings(self):
        from gflo.review import Reviewer
        class Client:
            observe = staticmethod(lambda *a, **kw: None)
            config = {'model': 'local'}
            bodies = []
            def request(self, path, body, timeout):
                self.bodies.append(body)
                return {'choices': [{'message': {'content': json.dumps({'decision':'repair','findings':[{'severity':'major','path':'missing.py','line':99,'evidence':'bad','repair':'fix'}], 'question':''})}}]}
        client = Client()
        with self.assertRaisesRegex(ValueError, 'source'):
            Reviewer(client).review_files('Fix value', {'app.py': 'value=1\n'})
        self.assertEqual(len(client.bodies[-1]['messages']), 2)
        self.assertNotIn('tools', client.bodies[-1])

    def test_incomplete_or_contradictory_review_never_accepts(self):
        for index, review in enumerate([{'decision': 'pass'}, {'decision':'pass','findings':[],'question':'Which policy?'}]):
            f = Factory(self.root / f'state-{index}', change, lambda *a: {'passed': True}, reviewer=lambda *a: review)
            run = f.create(self.task)
            with self.assertRaises(ValueError): f.resume(run)
            self.assertNotEqual(f.status(run)['status'], 'accepted')

    def test_deleted_review_evidence_invalidates_acceptance(self):
        from gflo.observe import Observer
        f = Factory(self.root / 'state', lambda *a: {}, lambda *a: {'passed':True}, reviewer=lambda *a: {'decision':'pass','findings':[],'question':''})
        run = f.create(self.task); f.resume(run)
        (f.state / run / 'attempts/1/review.json').unlink()
        self.assertEqual(f.status(run)['status'], 'invalidated')
        self.assertEqual(Observer(f.state).status(run)['status'], 'invalidated')

    def test_review_needs_input_is_not_repaired_without_a_new_contract(self):
        f = Factory(self.root / 'state', change, lambda *a: {'passed': True}, reviewer=lambda *a: {'decision':'needs_input','findings':[],'question':'Which rate?'})
        run = f.create(self.task)
        self.assertEqual(f.resume(run)['status'], 'needs_input')
        self.assertEqual(f.resume(run)['attempts'], 1)

    def test_worker_question_tool_produces_a_bounded_question(self):
        from gflo.worker import ModelWorker
        from test_worker import FakeSandbox
        workspace = self.root / 'workspace'; workspace.mkdir()
        worker = ModelWorker({'endpoint':'http://127.0.0.1:18000','model':'test'}, FakeSandbox())
        responses = iter([{'choices':[{'message':{'role':'assistant','tool_calls':[{'id':'q','function':{'name':'question','arguments':'{"question":"Flat fee or percentage?"}'}}]}}]}, {'choices':[{'message':{'content':'{"needed":true,"basis":"Undecided policy","guidance":"Ask which fee model."}'}}]}])
        worker.request = lambda *a, **kw: next(responses)
        result = worker(workspace, {'objective':'Undecided policy','checks':[],'max_turns':1}, None, 1)
        self.assertEqual(result['question'], 'Flat fee or percentage?')

    def test_review_profile_reserves_output_after_bounded_thinking(self):
        from gflo.review import Reviewer
        class Client:
            observe = staticmethod(lambda *a, **kw: None)
            config = {'model':'local'}
            def request(inner, path, body, timeout):
                self.assertEqual((body['thinking_budget_tokens'], body['thinking_token_budget']), (1024, 1024))
                self.assertEqual(body['max_tokens'], 4096)
                self.assertTrue(body['chat_template_kwargs']['enable_thinking'])
                self.assertEqual(timeout, 600)  # real-repository review payloads
                self.assertNotIn('tools', body)
                return {'choices':[{'message':{'content':'{"decision":"pass","findings":[],"question":""}'}}]}
        self.assertEqual(Reviewer(Client()).review_files('Keep value', {'app.py':'value=1\n'})['decision'], 'pass')

    def test_review_reasoning_effort_follows_the_configured_model_and_defaults_to_medium(self):
        from gflo.review import Reviewer
        seen = []
        class Client:
            observe = staticmethod(lambda *a, **kw: None)
            def __init__(inner, config): inner.config = config
            def request(inner, path, body, timeout):
                seen.append(body['reasoning_effort'])
                return {'choices':[{'message':{'content':'{"decision":"pass","findings":[],"question":""}'}}]}
        Reviewer(Client({'model':'local'})).review_files('Keep value', {'app.py':'value=1\n'})
        Reviewer(Client({'model':'local', 'review_reasoning':'high'})).review_files('Keep value', {'app.py':'value=1\n'})
        self.assertEqual(seen, ['medium', 'high'])

    def test_question_assessment_requires_grounding_and_preserves_product_choice(self):
        from gflo.review import assess_question
        class Client:
            config = {'model':'local'}
            observe = staticmethod(lambda *a, **kw: None)
            result = {'needed':True,'basis':'rate is undecided','guidance':'Ask which rate.'}
            def request(inner, *args, **kwargs):
                return {'choices':[{'message':{'content':json.dumps(inner.result)}}]}
        client = Client()
        self.assertTrue(assess_question(client,'The rate is undecided.','Which rate?')['needed'])
        client.result = {'needed':False,'basis':'only valid integers','guidance':'Invalid strings are outside scope; implement valid integers.'}
        self.assertFalse(assess_question(client,'Inputs are only valid integers.','What about invalid strings?')['needed'])
        client.result['basis'] = 'invented requirement'
        with self.assertRaises(RuntimeError): assess_question(client,'Inputs are only valid integers.','What about strings?')

    def test_unnecessary_question_returns_guidance_and_worker_continues(self):
        from gflo.worker import ModelWorker
        from test_worker import FakeSandbox
        workspace = self.root / 'workspace'; workspace.mkdir()
        worker = ModelWorker({'endpoint':'http://127.0.0.1:18000','model':'test'}, FakeSandbox())
        responses = iter([
            {'choices':[{'message':{'role':'assistant','tool_calls':[{'id':'q','function':{'name':'question','arguments':'{"question":"What about strings?"}'}}]}}]},
            {'choices':[{'message':{'content':'{"needed":false,"basis":"valid integers only","guidance":"Strings are outside the input contract."}'}}]},
            {'choices':[{'message':{'role':'assistant','content':'Implemented integer behavior'},'finish_reason':'stop'}]}])
        worker.request = lambda *a, **kw: next(responses)
        result = worker(workspace, {'objective':'Inputs are valid integers only.','checks':[],'max_turns':2}, None, 1)
        self.assertNotIn('question', result)
        self.assertEqual(result['turns'], 2)
        self.assertIn('Strings are outside', (workspace.parent / 'attempts/1/trajectory.jsonl').read_text())

    def test_invalid_question_assessment_stops_instead_of_inventing_policy(self):
        from gflo.worker import ModelWorker
        from test_worker import FakeSandbox
        workspace = self.root / 'workspace'; workspace.mkdir()
        worker = ModelWorker({'endpoint':'http://127.0.0.1:18000','model':'test'}, FakeSandbox())
        responses = iter([
            {'choices':[{'message':{'role':'assistant','tool_calls':[{'id':'q','function':{'name':'question','arguments':'{"question":"Which policy?"}'}}]}}]},
            {'choices':[{'message':{'content':'not json'}}]}])
        worker.request = lambda *a, **kw: next(responses)
        with self.assertRaisesRegex(RuntimeError, 'assessment'):
            worker(workspace, {'objective':'Undecided policy','checks':[],'max_turns':2}, None, 1)

    def test_a_second_answer_citing_a_line_past_the_end_keeps_its_findings_at_a_clamped_line(self):
        from gflo.review import Reviewer
        past = lambda line: {'decision': 'repair', 'question': '', 'findings': [
            {'severity': 'major', 'path': 'app.py', 'line': line, 'evidence': 'off by one', 'repair': 'fix it'}]}
        class Client:
            config = {'model': 'local'}
            def __init__(self, answers):
                self.answers, self.events = iter(answers), []
            def observe(self, phase, **fields):
                self.events.append((phase, fields))
            def request(self, path, body, **kw):
                return {'choices': [{'message': {'content': next(self.answers)}}]}
        files = {'app.py': 'x = 1\ny = 2\n'}
        client = Client([json.dumps(past(40)), json.dumps(past(41))])
        result = Reviewer(client).review_files('Objective', files)
        self.assertEqual((result['decision'], result['findings'][0]['line']), ('repair', 2))  # still blocks: a repair
        self.assertIn('review_located', [phase for phase, _ in client.events])
        client = Client([json.dumps(past(0)), json.dumps(past(0))])
        self.assertEqual(Reviewer(client).review_files('Objective', files)['findings'][0]['line'], 1)
        client = Client([json.dumps(past(40)), json.dumps(past(41))])
        with self.assertRaisesRegex(ValueError, 'valid source location'):  # measuring the reviewer: strict
            Reviewer(client, normalize_locations=False).review_files('Objective', files)

    def test_invalid_review_answer_is_retried_once_with_the_rejection(self):
        from gflo.review import Reviewer
        bad = {'decision': 'repair', 'question': '', 'findings': [
            {'severity': 'major', 'path': 'other.py', 'line': 1, 'evidence': 'e', 'repair': 'r'}]}
        good = {'decision': 'pass', 'findings': [], 'question': ''}
        class Client:
            config = {'model': 'local'}
            def __init__(self, answers):
                self.answers, self.systems, self.events = iter(answers), [], []
            def observe(self, phase, **fields):
                self.events.append((phase, fields))
            def request(self, path, body, **kw):
                self.systems.append(body['messages'][0]['content'])
                return {'choices': [{'message': {'content': next(self.answers)}}]}
        client = Client([json.dumps(bad), json.dumps(good)])
        self.assertEqual(Reviewer(client).review_files('Objective', {'app.py': 'x = 1\n'})['decision'], 'pass')
        self.assertNotIn('rejected', client.systems[0])
        self.assertIn('rejected by the controller: Review finding needs a valid source location', client.systems[1])
        # A finding about a file the candidate should have changed but did not (so it is not shown) needs a legal way to
        # be reported: job 145 lost a run to it (2026-12-11).
        self.assertIn('not among the files shown', client.systems[1])
        self.assertNotIn('not among the files shown', client.systems[0])
        invalid = [fields for phase, fields in client.events if phase == 'review_invalid']
        self.assertIn('other.py', invalid[0]['answer'])
        client = Client(['not json', json.dumps(bad)])  # a malformed answer is retried too; a second failure stops
        with self.assertRaisesRegex(ValueError, 'valid source location'):
            Reviewer(client).review_files('Objective', {'app.py': 'x = 1\n'})
        self.assertEqual(len(client.systems), 2)
        invalid = [fields for phase, fields in client.events if phase == 'review_invalid']
        self.assertEqual(len(invalid), 2)  # the answer that stopped the run is on record too
        self.assertIn('other.py', invalid[1]['answer'])

    def test_empty_assessment_response_has_a_useful_failure(self):
        from gflo.review import assess_question
        class Client:
            config = {'model':'local'}
            observe = staticmethod(lambda *a, **kw: None)
            def request(self, *a, **kw): return {'choices': []}
        with self.assertRaisesRegex(RuntimeError, 'malformed JSON verdict'):
            assess_question(Client(), 'The product policy is undecided.', 'Which policy?')

    def test_generated_binary_gets_actionable_repair_instead_of_crashing_review(self):
        seen=[]
        def worker(workspace, task, previous, attempt):
            seen.append(previous)
            cache=workspace/'app.pyc'
            if attempt==1: cache.write_bytes(b'\xa7\r\r\n\x00')
            else:
                self.assertIn('app.pyc', json.dumps(previous))
                cache.unlink()
            return {}
        f=Factory(self.root/'state', worker, lambda *a:{'passed':True}, reviewer=lambda *a:{'decision':'pass','findings':[],'question':''})
        run=f.create(self.task)
        self.assertEqual(f.resume(run)['status'],'accepted')
        self.assertEqual(len(seen),2)


class ReviewModelTests(unittest.TestCase):
    """A separate reviewer model (config review_model): the role mix the role benchmark is meant to decide."""

    class Client:
        def __init__(self, config):
            self.config, self.bodies, self.observed = config, [], []

        def observe(self, phase, **fields):
            self.observed.append(fields['model'])

        def request(self, path, body, timeout=None):
            self.bodies.append(body)
            return {'choices': [{'message': {'content': '{"ok": true}'}}]}

    def test_review_calls_use_review_model_when_set(self):
        from gflo.review import complete
        client = self.Client({'model': 'coder-x', 'review_model': 'reviewer-y'})
        complete(client, 'sys', 'payload', 'review_wait')
        self.assertEqual((client.bodies[0]['model'], client.observed[0]), ('reviewer-y', 'reviewer-y'))

    def test_without_review_model_the_worker_model_reviews(self):
        from gflo.review import complete
        client = self.Client({'model': 'coder-x'})
        complete(client, 'sys', 'payload', 'review_wait')
        self.assertEqual(client.bodies[0]['model'], 'coder-x')

    def test_effort_uses_actual_reviewer_and_preserves_explicit_experiments(self):
        from gflo.review import complete
        for model in ('qwen4-35b', 'qwen4-35b-nvfp4'):
            for config, expected in [
                ({'model': model}, 'high'),
                ({'model': 'other', 'review_model': model}, 'high'),
                ({'model': model, 'review_model': 'other'}, 'medium'),
                ({'model': model, 'review_reasoning': 'none'}, 'none'),
            ]:
                client = self.Client(config)
                complete(client, 'sys', 'payload', 'review_wait')
                self.assertEqual(client.bodies[0]['reasoning_effort'], expected)
