"""Request → steps engine (unit 26b, ops/factory/engine.py): a fake model drives a 3-step request end to end through
the real change queue (with the queue tests' stand-in for `gflo run`); a failing step stops integration; the record
replays the run; a rerun continues without asking the model again."""
import datetime
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'factory'))
import engine  # noqa: E402
from gflo.queue import run_queue  # noqa: E402
from tests.test_queue import FAKE_RUN  # noqa: E402

REGISTRY = {'models': {'local-a': {'reasoning': 'high'}, 'local-b': {'reasoning': 'low'}}}
INTENT = {'objective': 'Notes list the three parts.', 'acceptance': ['notes.txt names parse, store and show'],
          'out_of_scope': [], 'question': None}
PLAN = {'steps': [{'id': 'parse', 'objective': 'add parse'}, {'id': 'store', 'objective': 'add store'},
                  {'id': 'show', 'objective': 'add show'}]}
FINAL = {'criteria': [{'id': 'A1', 'criterion': 'notes.txt names parse, store and show', 'met': True, 'evidence': 'notes.txt:2-4'}],
         'decision': 'accept', 'summary': 'The notes now list all three parts.'}


class FakeModel:
    """Answers by stage (recognised from the system prompt); records every request it was sent."""

    def __init__(self, answers, log, bodies=None):
        self.answers, self.log, self.bodies = answers, log, bodies if bodies is not None else []

    def request(self, path, body, timeout=None):
        system = body['messages'][0]['content']
        from gflo.review import QUESTION_SYSTEM
        stage = {engine.INTENT: 'intent'}.get(system) or ('question_review' if system.startswith(QUESTION_SYSTEM) else
            'plan' if system.startswith(engine.PLAN) else 'repair' if system.startswith(engine.REPAIR) else 'final')
        self.log.append((stage, body['model'], body['reasoning_effort']))
        self.bodies.append((stage, body))
        answer = self.answers[stage]
        content = answer.pop(0) if isinstance(answer, list) else answer
        if content == 'CUT':  # stopped at the token budget, mid-answer
            return {'choices': [{'message': {'content': '{"criteria": [{"crit'}, 'finish_reason': 'length'}]}
        return {'choices': [{'message': {'content': content if isinstance(content, str) else json.dumps(content)}, 'finish_reason': 'stop'}]}


class Engine(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        (self.repo / 'notes.txt').write_text('base\n')
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.repo)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'b'], check=True)
        self.log, self.statuses = [], {}
        self.objectives, self.bodies = [], []
        self.answers = {'intent': INTENT, 'plan': PLAN, 'final': FINAL,
                        'question_review': {'needed': True, 'basis': 'List the parts in the notes.',
                                            'guidance': 'The storage policy needs an owner decision.'}}
        self.config = {'model': 'local-a', 'review_model': 'local-b'}
        self.refused = {}  # PyPI stand-in: package name -> why it is refused
        real = self.real_package_problems = engine.package_problems
        patcher = mock.patch.object(engine, 'package_problems', lambda reqs, fetch=None: real(reqs, fetch=lambda n: None if n in self.refused else
                                    {'releases': {'1': [{'upload_time_iso_8601': '2020-01-01T00:00:00Z'}]}}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_steps(self, verdicts=()):
        verdicts = iter(verdicts)

        def build(repo, objective, out):
            self.objectives.append(objective)  # the stand-in run writes the step's own instruction, not the note
            out.mkdir(parents=True)
            (out / 'task.json').write_text(json.dumps({'repo': str(repo), 'objective': objective.split('\n\n')[0]}))

        def status(run):
            return {'status': self.statuses.setdefault(run, next(verdicts, 'accepted'))}

        def run_steps(spec, queue_out, coder_config):
            self.coder_config = json.loads(Path(coder_config).read_text())
            return run_queue(spec, queue_out, state=self.root / 'state', config=coder_config,
                             environment_store=self.root / 'envs', build_task=build,
                             command=[sys.executable, '-c', FAKE_RUN], status=status)
        return run_steps

    def request(self, verdicts=(), text='List the parts in the notes.'):
        return engine.run_request(text, self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                  client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                  run_steps=self.run_steps(verdicts))

    def test_work_kept_from_an_earlier_run_reaches_the_planner_and_the_change_is_shown_from_before_it(self):
        start = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
        self.config = dict(self.config, carried=[{'run': '100', 'steps': ['gflo queue step parse (run x)']}], change_base=start)
        record = self.request()
        plan = json.loads(next(b for s, b in self.bodies if s == 'plan')['messages'][1]['content'])
        self.assertEqual(plan['already_done'], ['gflo queue step parse (run x)'])
        self.assertIn('already_done', next(b for s, b in self.bodies if s == 'plan')['messages'][0]['content'])
        self.assertEqual(record['base'], start)

    def test_a_three_step_request_is_delivered_end_to_end(self):
        record = self.request()
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(record['steps']['committed'], 5)  # the plan's three steps, then the end-to-end test in two
        self.assertEqual([s['id'] for s in record['plan']['steps']], ['parse', 'store', 'show', 'end-to-end'])
        spec = json.loads((self.root / 'out' / 'queue-spec.json').read_text())
        self.assertEqual([s['id'] for s in spec['steps']], ['parse', 'store', 'show', 'end-to-end-harness', 'end-to-end'])
        self.assertIn('only its harness', self.objectives[-2])  # first the process that starts and stops the program
        self.assertIn('Leave the acceptance criteria to the next step', self.objectives[-2])
        self.assertIn('start the program exactly as the README', self.objectives[-1])
        self.assertIn('- notes.txt names parse, store and show', self.objectives[-1])  # the criteria it exercises
        self.assertIn('deploy.json at the top of the repository, {"command": [how to start it]', self.objectives[-1])
        clone = self.root / 'out' / 'queue' / 'integration'
        self.assertTrue((clone / 'notes.txt').read_text().startswith('base\nadd parse\nadd store\nadd show\n'))
        self.assertIn('+add show', (self.root / 'out' / 'queue' / 'feature.patch').read_text())
        # each stage at its role slot: intent and plan with the coder's model, final acceptance with the reviewer
        self.assertEqual(self.log, [('intent', 'local-a', 'high'), ('plan', 'local-a', 'high'), ('final', 'local-b', 'low')])
        self.assertEqual((self.coder_config['model'], self.coder_config['review_model']), ('local-a', 'local-b'))
        self.assertEqual((self.repo / 'notes.txt').read_text(), 'base\n')  # the source repository is only read

    def test_repair_cannot_deliver_without_a_new_final_end_to_end_step(self):
        self.answers['repair'] = {'diagnosis': 'store failed', 'action': 'replan',
                                  'steps': [{'id': 'store2', 'objective': 'add store'}]}
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual(record['status'], 'delivered')
        self.assertIn('start the program exactly as the README', self.objectives[-1])
        self.assertEqual(record['verification']['commit'],
                         subprocess.run(['git', '-C', record['integration'], 'rev-parse', 'HEAD'],
                                        check=True, capture_output=True, text=True).stdout.strip())

    def test_final_verdict_requires_exactly_all_original_criteria_and_evidence(self):
        expected = [{'id': 'A1', 'criterion': 'one'}, {'id': 'A2', 'criterion': 'two'}]
        good = {'decision': 'accept', 'criteria': [dict(c, met=True, evidence='file:1 observed') for c in expected]}
        self.assertIsNone(engine.check_final(good, expected))
        for rows in ([], good['criteria'][:1], good['criteria'] * 2,
                     [dict(c, evidence='') for c in good['criteria']],
                     [dict(c, id='unknown') for c in good['criteria']],
                     [dict(c, criterion='another requirement') for c in good['criteria']]):
            with self.subTest(rows=rows):
                self.assertIsNotNone(engine.check_final(dict(good, criteria=rows), expected))

    def test_a_failing_step_is_repaired_on_top_of_the_accepted_work_and_delivered(self):
        self.answers['repair'] = {'diagnosis': 'store edited the manifest', 'action': 'replan',
                                  'steps': [{'id': 'store2', 'objective': 'add store'}, {'id': 'show2', 'objective': 'add show'}]}
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual([(r['failed_step'], r['action'], r['queue']) for r in record['repairs']], [('store', 'replan', 'queue-r1')])
        final = self.root / 'out' / 'queue-r1' / 'integration'
        self.assertEqual(record['integration'], str(final))
        self.assertTrue((final / 'notes.txt').read_text().startswith('base\nadd parse\nadd store\nadd show\n'))
        self.assertIn('start the program exactly as the README', self.objectives[-1])
        self.assertEqual([s for s, *_ in self.log], ['intent', 'plan', 'repair', 'final'])
        # the first round stopped before its end-to-end harness, so the repair round builds it (control-plane#1, 2026-12-13)
        repair_spec = json.loads((self.root / 'out' / 'queue-r1-spec.json').read_text())
        self.assertEqual([s['id'] for s in repair_spec['steps']], ['store2', 'show2', 'end-to-end-harness', 'end-to-end-queue-r1'])
        self.assertIn('[\\"parse\\"]', json.dumps(json.dumps(self.repair_evidence())))  # the repair saw what was accepted

    def test_an_accepted_run_with_a_later_commit_loses_its_end_to_end_evidence(self):
        record = self.request()
        subprocess.run(['git', '-C', record['integration'], '-c', 'user.name=T', '-c', 'user.email=t@l',
                        'commit', '--allow-empty', '-qm', 'unverified later change'], check=True)
        again = self.request()
        self.assertEqual(again['status'], 'stopped')
        self.assertIsNone(again['verification'])

    def test_a_legacy_empty_cached_acceptance_is_rechecked_against_original_criteria(self):
        self.request()
        path = self.root / 'out' / 'record.json'
        data = json.loads(path.read_text())
        data['final'] = {'decision': 'accept', 'criteria': []}
        path.write_text(json.dumps(data))
        asked = len(self.log)
        self.assertEqual(self.request()['status'], 'delivered')
        self.assertEqual([s for s, *_ in self.log[asked:]], ['final'])

    def test_role_skill_content_is_pinned_for_a_resumed_request(self):
        skill = self.root / 'planner.md'
        skill.write_text('Inspect interfaces before splitting work.')
        self.config['role_skills'] = {'planner': str(skill)}
        record = self.request()
        self.assertNotEqual(record['profiles']['planner']['skill_sha256'], record['profiles']['qa']['skill_sha256'])
        skill.write_text('A different skill.')
        with self.assertRaisesRegex(engine.EngineError, 'model or skill changed'):
            self.request()

    def repair_evidence(self):
        return json.loads(next(b for s, b in self.bodies if s == 'repair')['messages'][1]['content'])['accepted']

    def test_a_repair_sees_the_failed_log_may_add_packages_and_the_final_check_sees_every_round(self):
        self.project()
        self.answers['repair'] = {'diagnosis': 'store needs a package', 'action': 'retry', 'dependencies': ['requests'],
                                  'steps': [{'id': 'store2', 'objective': 'add store'}, {'id': 'show2', 'objective': 'add show'}]}
        record = engine.run_request('List the parts.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(['accepted', 'exhausted']), add_dependencies=True)
        self.assertEqual((record['status'], record['dependencies']), ('delivered', ['requests']))
        evidence = json.loads(next(b for s, b in self.bodies if s == 'repair')['messages'][1]['content'])
        self.assertIn('Run: ', evidence['log_tail'])  # the failed step's own log
        self.assertEqual(evidence['failed_step'], 'store')
        final = self.root / 'out' / 'queue-r1' / 'integration'
        self.assertIn('dependencies = ["requests"]', (final / 'pyproject.toml').read_text())  # declared on the accepted work
        patch = json.loads(next(b for s, b in self.bodies if s == 'final')['messages'][1]['content'])['patch']
        for line in ('+add parse', '+add store', '+add show', '+dependencies = ["requests"]'):
            self.assertIn(line, patch)  # the whole change since the start, not the last round only

    def test_a_round_that_did_not_start_is_repaired_on_the_accepted_work(self):  # QA L1 (R2, R15)
        self.project()
        self.answers['repair'] = [{'diagnosis': 'd', 'action': 'retry', 'steps': [{'id': f's{i}', 'objective': 'add store'},
                                                                                  {'id': f'w{i}', 'objective': 'add show'}]} for i in (1, 2)]
        self.answers['repair'][1]['dependencies'] = ['requests']  # declared on the accepted work, not the source
        inner = self.run_steps(['accepted', 'exhausted'])

        def run_steps(spec, queue_out, coder):
            if Path(queue_out).name == 'queue-r1':
                return {'committed': 0, 'steps': 2, 'report': ''}  # this round's queue never started
            return inner(spec, queue_out, coder)
        record = engine.run_request('List', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies), run_steps=run_steps, add_dependencies=True)
        self.assertEqual(json.loads((self.root / 'out' / 'queue-r2-spec.json').read_text())['repo'],
                         str(self.root / 'out' / 'queue' / 'integration'))
        self.assertEqual(record['status'], 'delivered')
        self.assertTrue((Path(record['integration']) / 'notes.txt').read_text().startswith('base\nadd parse\nadd store\nadd show\n'))
        self.assertIn('requests', (Path(record['integration']) / 'pyproject.toml').read_text())

    def test_a_repair_that_needs_packages_without_permission_asks_the_owner(self):  # QA L1 (R13)
        self.answers['repair'] = {'diagnosis': 'd', 'action': 'retry', 'dependencies': ['requests'],
                                  'steps': [{'id': 'store2', 'objective': 'add store'}]}
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual(record['status'], 'needs owner')
        self.assertIn('requests', record['outcome']['question'])
        self.assertFalse((self.root / 'out' / 'queue-r1').exists())
        self.assertIn('## Repairs', engine.show(self.root / 'out'))  # QA L5: the replay shows the repair

    def test_repairs_are_bounded_then_the_build_stops_and_the_final_check_is_not_asked(self):
        self.answers['repair'] = [{'diagnosis': 'd', 'action': 'retry', 'steps': [{'id': 'store-r1', 'objective': 'add store'}]},
                                  {'diagnosis': 'Repeated failure; separate implementation and verification', 'action': 'replan',
                                   'steps': [{'id': 'store-r2', 'objective': 'implement storage only'},
                                             {'id': 'verify-r2', 'objective': 'verify storage independently'}]}]
        record = self.request(verdicts=['accepted', 'exhausted', 'exhausted', 'exhausted'])
        self.assertEqual((record['status'], record['outcome']['stopped_at'], len(record['repairs'])), ('stopped', 'store-r2', 2))
        self.assertEqual((self.root / 'out' / 'queue-r2' / 'integration' / 'notes.txt').read_text(), 'base\nadd parse\n')
        self.assertNotIn('final', [stage for stage, *_ in self.log])

    def test_a_repair_may_ask_the_owner_and_may_not_reuse_step_ids(self):
        self.answers['repair'] = [{'diagnosis': 'd', 'action': 'retry', 'steps': [{'id': 'store', 'objective': 'again'}]},
                                  {'diagnosis': 'd', 'action': 'ask', 'question': 'Which store: files or SQLite?'}]
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual((record['status'], record['outcome']['question']), ('needs owner', 'Which store: files or SQLite?'))
        retry = [b for s, b in self.bodies if s == 'repair'][-1]['messages'][-1]['content']
        self.assertIn('step ids already used: store', retry)

    def test_a_second_repair_sees_ids_from_failed_and_unstarted_repair_steps(self):
        class RepairModel(FakeModel):
            def request(model, path, body, timeout=None):
                if body['messages'][0]['content'].startswith(engine.REPAIR):
                    evidence = json.loads(body['messages'][1]['content'])
                    used = {s['id'] for s in evidence['plan']} | set(evidence.get('used_step_ids', []))
                    number = 2
                    while {f'store-r{number}', f'show-r{number}'} & used:
                        number += 1
                    model.answers['repair'] = {'diagnosis': 'Split the remaining work', 'action': 'replan',
                        'steps': [{'id': f'store-r{number}', 'objective': f'add store {number}'},
                                  {'id': f'show-r{number}', 'objective': f'add show {number}'}]}
                return super().request(path, body, timeout)

        record = engine.run_request('List the parts.', self.repo, self.root / 'out', config=self.config,
                                    registry=REGISTRY,
                                    client_for=lambda role, local: RepairModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(['accepted', 'exhausted', 'exhausted']))
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(len(record['repairs']), 2)
        evidence = [json.loads(b['messages'][1]['content']) for s, b in self.bodies if s == 'repair']
        self.assertEqual(evidence[0]['used_step_ids'], sorted(s['id'] for s in record['plan']['steps']))
        self.assertEqual(evidence[1]['used_step_ids'], sorted(evidence[0]['used_step_ids'] + ['store-r2', 'show-r2']))
        self.assertEqual([s['id'] for s in record['repairs'][1]['steps']], ['store-r3', 'show-r3'])

    def test_repair_uses_named_observation_then_preserves_accepted_work_and_final_gate(self):
        from types import SimpleNamespace
        observation = {'target_id': 'https-operation', 'phase': 'https', 'passed': False, 'error_category': 'auth'}
        diagnostics = SimpleNamespace(policy_hash='owner-pinned', targets={'https-operation': {'description': 'https operation'}},
                                      probe=mock.Mock(return_value=observation))
        self.answers['repair'] = [
            {'action': 'diagnose', 'diagnosis': 'Distinguish app failure from authorization', 'target': 'http://169.254.169.254/'},
            {'action': 'diagnose', 'diagnosis': 'Check the approved route', 'target': 'https-operation'},
            {'action': 'replan', 'diagnosis': 'Separate route-independent implementation and verification',
             'steps': [{'id': 'store2', 'objective': 'add store'}, {'id': 'show2', 'objective': 'add show'}]}]
        record = engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(['accepted', 'exhausted']), diagnostics=diagnostics)
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(record['diagnostic_observations'], [observation])
        self.assertEqual(diagnostics.probe.call_count, 1)  # malicious URL never reaches the network callback
        self.assertEqual(diagnostics.probe.call_args.args, ('https-operation',))
        self.assertLessEqual(diagnostics.probe.call_args.kwargs['timeout'], 10)
        self.assertRegex(diagnostics.probe.call_args.kwargs['candidate_commit'], r'^[0-9a-f]{40}$')
        self.assertEqual(record['steps']['done']['end-to-end-queue-r1']['commit'], record['verification']['commit'])
        diagnostics.policy_hash = 'changed'
        with self.assertRaisesRegex(engine.EngineError, 'diagnostic policy changed'):
            engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                               client_for=lambda *args: self.fail('policy change must stop before model execution'),
                               run_steps=self.run_steps(), diagnostics=diagnostics)

    def test_repair_resolves_a_technical_question_internally_without_spending_another_repair(self):
        self.answers['question_review'] = {'needed': False, 'basis': 'List the parts in the notes.',
                                           'guidance': 'The accepted intent already names parse, store and show.'}
        self.answers['repair'] = [
            {'diagnosis': 'Clarify the scope', 'action': 'ask', 'question': 'Should the notes include parse, store and show?'},
            {'diagnosis': 'Use the existing acceptance', 'action': 'replan',
             'steps': [{'id': 'store2', 'objective': 'add store'}, {'id': 'show2', 'objective': 'add show'}]}]
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(len(record['repairs']), 1)
        self.assertFalse(record['question_assessments'][0]['needed'])
        repair_payloads = [json.loads(body['messages'][1]['content']) for stage, body in self.bodies if stage == 'repair']
        self.assertTrue(repair_payloads[-1]['internal_clarifications'])

    def test_same_candidate_failure_cannot_blindly_retry_again(self):
        self.answers['repair'] = [
            {'diagnosis': 'First attempt', 'action': 'retry', 'steps': [{'id': 'again1', 'objective': 'add store'}]},
            {'diagnosis': 'Same attempt renamed', 'action': 'retry', 'steps': [{'id': 'again2', 'objective': 'add store'}]},
            {'diagnosis': 'Split the failing operation', 'action': 'replan',
             'steps': [{'id': 'isolate', 'objective': 'isolate storage format'}, {'id': 'verify', 'objective': 'verify storage'}]}]
        record = self.request(verdicts=['accepted', 'exhausted', 'exhausted'])
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(record['repairs'][-1]['action'], 'replan')
        self.assertTrue(any('blind retry' in body['messages'][-1]['content']
                            for stage, body in self.bodies if stage == 'repair'))

    def test_a_repair_decided_but_not_run_continues_on_rerun(self):
        self.answers['repair'] = {'diagnosis': 'd', 'action': 'retry', 'steps': [{'id': 'store2', 'objective': 'add store'},
                                                                                 {'id': 'show2', 'objective': 'add show'}]}
        real = self.run_steps

        def crash_on_round_two(verdicts=()):
            inner = real(verdicts)

            def run(spec, queue_out, coder):
                if Path(queue_out).name == 'queue-r1':
                    raise KeyboardInterrupt
                return inner(spec, queue_out, coder)
            return run
        self.run_steps = crash_on_round_two
        with self.assertRaises(KeyboardInterrupt):
            self.request(verdicts=['accepted', 'exhausted'])
        self.run_steps = real
        asked = len(self.log)
        self.assertEqual(self.request()['status'], 'delivered')
        self.assertEqual([s for s, *_ in self.log[asked:]], ['final'])  # the recorded repair is not asked again

    def test_the_record_replays_the_run_and_a_rerun_does_not_ask_again(self):
        self.request()
        text = engine.show(self.root / 'out')
        for expected in ('# Request: delivered', 'Notes list the three parts.', '1. `parse`: add parse',
                         '5 of 5 committed.', 'Decision: accept', 'met: notes.txt names parse'):
            self.assertIn(expected, text)
        stages = [json.loads(line)['stage'] for line in (self.root / 'out' / 'events.jsonl').read_text().splitlines()]
        self.assertEqual(stages, ['request', 'intent', 'plan', 'dependencies', 'base', 'steps', 'integration', 'final', 'verification', 'outcome'])
        asked = len(self.log)
        self.assertEqual(self.request()['status'], 'delivered')
        self.assertEqual(len(self.log), asked)

    def test_an_unclear_request_stops_with_one_question_for_the_owner(self):
        self.answers['intent'] = {'question': 'Which notes file: notes.txt or docs/notes.md?'}
        record = self.request()
        self.assertEqual((record['status'], record['outcome']['question']), ('needs owner', 'Which notes file: notes.txt or docs/notes.md?'))
        self.assertIn('## Question for the owner', engine.show(self.root / 'out'))

    def test_a_malformed_answer_gets_one_corrective_retry_then_stops(self):
        self.answers['plan'] = ['not json', {'steps': [{'id': 'a b', 'objective': 'x'}]}]
        with self.assertRaisesRegex(engine.EngineError, 'plan: the model gave no usable answer .*step ids'):
            self.request()
        self.answers['plan'] = ['{"steps": []}', PLAN]
        self.assertEqual(self.request()['status'], 'delivered')  # the rerun continues from the recorded intent

    def test_an_accept_with_an_unmet_criterion_is_not_taken_and_a_reject_is_reported(self):
        unmet = dict(FINAL, criteria=[dict(FINAL['criteria'][0], met=False)])
        reject = dict(unmet, decision='reject', summary='Show is missing.')
        self.answers['final'] = [unmet, reject, reject, reject]
        self.answers['repair'] = [{'diagnosis': 'd', 'action': 'retry', 'steps': [{'id': f'fix{i}', 'objective': 'add fix'}]} for i in (1, 2)]
        record = self.request()
        self.assertEqual((record['status'], record['outcome']['repairs']), ('rejected', 2))  # after the repairs, reported

    def test_a_rejected_change_is_repaired_from_its_unmet_criteria_then_accepted(self):
        reject = dict(FINAL, criteria=[dict(FINAL['criteria'][0], met=False, evidence='no show')], decision='reject',
                      summary='Show is missing.')
        self.answers['final'] = [reject, FINAL]
        self.answers['repair'] = {'diagnosis': 'show was not wired', 'action': 'replan', 'steps': [{'id': 'wire', 'objective': 'add wiring'}]}
        record = self.request()
        self.assertEqual(record['status'], 'delivered')
        evidence = json.loads(next(b for s, b in self.bodies if s == 'repair')['messages'][1]['content'])
        self.assertEqual(evidence['final_check']['unmet'][0]['evidence'], 'no show')
        self.assertEqual(evidence['accepted'], ['parse', 'store', 'show', 'end-to-end-harness', 'end-to-end'])
        repair_spec = json.loads((self.root / 'out' / 'queue-r1-spec.json').read_text())  # the harness exists by then
        self.assertNotIn('end-to-end-harness', [s['id'] for s in repair_spec['steps']])
        repair = record['repairs'][0]
        self.assertEqual((repair['failed_step'], repair['final_check']['decision'], repair['queue']), ('final check', 'reject', 'queue-r1'))
        self.assertIn('add wiring\nAdd or extend an end-to-end test', (Path(record['integration']) / 'notes.txt').read_text())
        self.assertEqual([s for s, *_ in self.log], ['intent', 'plan', 'final', 'repair', 'final'])
        brief = json.loads(next(b for s, b in self.bodies if s == 'final')['messages'][1]['content'])
        self.assertEqual(brief['omitted_files'], [])  # the check is told what it was not shown

    def test_a_deploy_json_the_deploy_would_refuse_is_repaired_before_the_final_check(self):
        bad = '{"command": ["python", "-m", "app"], "port": 8000, "health": {"path": "/healthz"}}'
        good = '{"command": ["python", "-m", "app"], "port": 8000, "health": "/healthz", "smoke": {"path": "/", "status": 200, "contains": "demo"}}'
        self.answers['plan'] = {'steps': PLAN['steps'] + [{'id': 'manifest-file', 'objective': 'deploy:' + bad}]}
        self.answers['repair'] = {'diagnosis': 'health must be a path', 'action': 'replan',
                                  'steps': [{'id': 'fix-health', 'objective': 'deploy:' + good}]}
        record = self.request()
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual([s for s, *_ in self.log], ['intent', 'plan', 'repair', 'final'])  # no model judged the bad one
        # two targeted fix rounds (here they change nothing) come first and do not use up the planner's repairs
        self.assertEqual([r.get('kind') for r in record['repairs']], ['manifest', 'manifest', None])
        self.assertIn('The deploy refuses deploy.json', self.objectives[-4])
        evidence = json.loads(next(b for s, b in self.bodies if s == 'repair')['messages'][1]['content'])
        self.assertIn('"health" must be a path', evidence['final_check']['unmet'][0]['evidence'])
        self.assertEqual(json.loads((Path(record['integration']) / 'deploy.json').read_text())['health'], '/healthz')

    def test_a_refused_deploy_json_gets_a_targeted_fix_round_outside_the_repair_budget(self):
        bad = '{"command": ["python", "-m", "app"], "port": 8000, "health": {"path": "/healthz"}}'
        good = '{"command": ["python", "-m", "app"], "port": 8000, "health": "/healthz", "smoke": {"path": "/", "status": 200, "contains": "demo"}}'
        self.answers['plan'] = {'steps': PLAN['steps'] + [{'id': 'manifest-file', 'objective': 'deploy:' + bad}]}
        fix = 'deploy:' + good.replace('{', '{{').replace('}', '}}') + '\n\n{}'  # the stand-in coder writes the good one
        with mock.patch.object(engine, 'MANIFEST_FIX', fix):
            record = self.request()
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual([s for s, *_ in self.log], ['intent', 'plan', 'final'])  # no planner repair spent on it
        self.assertEqual([(r['kind'], r['queue']) for r in record['repairs']], [('manifest', 'manifest-1')])
        self.assertIn('"health" must be a path', record['repairs'][0]['diagnosis'])
        self.assertEqual((record['steps']['queue'], record['steps']['e2e_id']), ('manifest-1', 'end-to-end-manifest-1'))
        self.assertEqual(json.loads((Path(record['integration']) / 'deploy.json').read_text())['health'], '/healthz')
        self.assertEqual(record['verification']['queue'], 'manifest-1')

    def test_the_deploy_check_is_the_deploys_own(self):
        self.assertIsNone(engine.deploy_problem(self.repo))  # no deploy.json: nothing to check
        for spec, why in [({'command': ['app'], 'port': 8000, 'health': '/h', 'env': {'BIND': '127.0.0.1'}}, 'must listen on 0.0.0.0'),
                          ({'command': ['app'], 'port': 80}, 'port'), ({'command': ['app'], 'port': 8000, 'env': {'API_TOKEN': 'x'}}, 'secret')]:
            (self.repo / 'deploy.json').write_text(json.dumps(spec))
            self.assertIn(why, engine.deploy_problem(self.repo))
        (self.repo / 'deploy.json').write_text(json.dumps({'command': ['app'], 'port': 8000, 'health': '/h', 'env': {'BIND': '0.0.0.0'},
                                                        'smoke': {'path': '/', 'status': 200, 'contains': 'demo'}}))
        self.assertIsNone(engine.deploy_problem(self.repo))
        # a setting the owner's runtime grant supplies may not be set again (control-plane#1, 2026-12-13)
        (self.repo / 'deploy.json').write_text(json.dumps({'command': ['app'], 'port': 8000, 'health': '/h',
                                                        'env': {'BIND': '0.0.0.0', 'CATALOG_PATH': '/run/gflo/catalog.json'},
                                                        'smoke': {'path': '/', 'status': 200, 'contains': 'demo'}}))
        self.assertIsNone(engine.deploy_problem(self.repo))  # no grant: nothing protected
        problem = engine.deploy_problem(self.repo, ['CATALOG_PATH', 'FORGEJO_READ_TOKEN'])
        self.assertIn('owner-supplied runtime setting: CATALOG_PATH', problem)
        self.assertNotIn('FORGEJO_READ_TOKEN', problem)
        # a CI workflow that pins the service to loopback for its steps (control-plane PR 12, 2026-12-13)
        (self.repo / 'deploy.json').write_text(json.dumps({'command': ['app'], 'port': 8000, 'health': '/h', 'env': {'BIND': '0.0.0.0'},
                                                        'smoke': {'path': '/', 'status': 200, 'contains': 'demo'}}))
        workflows = self.repo / '.forgejo' / 'workflows'
        workflows.mkdir(parents=True)
        (workflows / 'ci.yml').write_text('jobs:\n  test:\n    env:\n      BASE_URL: http://localhost:8000\n      PORT: "8000"\n')
        self.assertIsNone(engine.deploy_problem(self.repo))  # a client URL and a port are fine
        (workflows / 'ci.yml').write_text('jobs:\n  test:\n    env:\n      CONTROL_PLANE_HOST: "127.0.0.1"  # bind\n')
        self.assertIn('.forgejo/workflows/ci.yml sets CONTROL_PLANE_HOST=127.0.0.1', engine.deploy_problem(self.repo))

    def test_earlier_attempts_reach_the_planner_which_must_differ_and_never_repeat_one(self):
        earlier = [{'run': '1', 'outcome': 'rejected', 'plan': ['add parse', 'add store', 'add show'],
                    'unmet': ['notes.txt names show: missing']}]
        again = dict(PLAN)  # the failed plan again, and without saying what differs: refused twice, so the build stops
        self.answers['plan'] = [again, again]
        with self.assertRaises(engine.EngineError):
            engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                               client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                               run_steps=self.run_steps(), earlier=earlier)
        plan_call = next(b for s, b in self.bodies if s == 'plan')
        self.assertIn('Do not repeat an approach that failed', plan_call['messages'][0]['content'])
        self.assertEqual(json.loads(plan_call['messages'][1]['content'])['earlier_attempts'], earlier)
        self.assertIn('"different" must say', self.bodies[-1][1]['messages'][-1]['content'])
        self.assertEqual(engine.check_different(dict(PLAN, different='wire show first'), earlier)[:27], 'this plan repeats attempt 1')
        other = {'steps': [{'id': 'show', 'objective': 'add show first'}], 'different': 'show first'}
        self.assertIsNone(engine.check_different(other, earlier))
        self.assertIsNone(engine.check_different(PLAN, []))  # a first attempt is free

    def test_a_repair_sees_the_earlier_attempts_too(self):
        earlier = [{'run': '1', 'outcome': 'stopped', 'plan': ['add everything'], 'stopped_at': 'everything'}]
        self.answers['plan'] = dict(PLAN, different='three small steps instead of one')
        self.answers['repair'] = {'diagnosis': 'x', 'action': 'retry', 'steps': [{'id': 'again', 'objective': 'add show'}]}
        record = engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(['accepted', 'accepted', 'exhausted']), earlier=earlier)
        self.assertEqual(record['earlier'], earlier)
        evidence = json.loads(next(b for s, b in self.bodies if s == 'repair')['messages'][1]['content'])
        self.assertEqual(evidence['earlier_attempts'], earlier)

    def test_a_plan_from_the_master_is_used_when_it_passes_the_checks_and_refused_when_not(self):
        earlier = [{'run': '1', 'outcome': 'rejected', 'plan': ['add parse', 'add store', 'add show']}]
        given = {'steps': [{'id': 'all', 'objective': 'add parse store show'}], 'dependencies': [], 'different': 'one step'}
        record = engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(), earlier=earlier, plan=given)
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(([s['id'] for s in record['plan']['steps']], record['plan']['by']), (['all', 'end-to-end'], 'master'))
        self.assertNotIn('plan', [s for s, *_ in self.log])  # the local planner was not asked
        self.answers['plan'] = dict(PLAN, steps=[{'id': 'x', 'objective': 'add x'}], different='x first')
        repeat = dict(PLAN, different='the same again')  # the master repeats the failed plan: the local planner plans
        record = engine.run_request('List the parts in the notes.', self.repo, self.root / 'out2', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(), earlier=earlier, plan=repeat)
        self.assertIn('repeats attempt 1', record['given_plan']['refused'])
        self.assertEqual([s['id'] for s in record['plan']['steps']], ['x', 'end-to-end'])

    def test_a_repair_may_search_the_web_twice_then_decides_with_the_results(self):
        searched = []

        def web(query):
            searched.append(query)
            return f'1. Docs for {query}'
        self.answers['repair'] = [
            {'action': 'search', 'diagnosis': 'odd error', 'query': 'uvicorn bind 0.0.0.0 docker'},
            {'action': 'search', 'diagnosis': 'odd error', 'query': 'connect to 10.0.0.5 refused'},  # private: corrected
            {'action': 'search', 'diagnosis': 'odd error', 'query': 'pytest fixture scope'},
            {'action': 'search', 'diagnosis': 'odd error', 'query': 'one more'},  # none left: corrected
            {'diagnosis': 'bind all interfaces', 'action': 'retry', 'steps': [{'id': 'again', 'objective': 'add show'}]}]
        record = engine.run_request('List the parts in the notes.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(['accepted', 'accepted', 'exhausted']), web=web)
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(searched, ['uvicorn bind 0.0.0.0 docker', 'pytest fixture scope'])
        self.assertEqual(record['repairs'][0]['searches'], searched)
        repairs = [b for s, b in self.bodies if s == 'repair']
        self.assertIn('never with the project', repairs[0]['messages'][0]['content'])
        self.assertIn('names something private', repairs[2]['messages'][-1]['content'])
        last = json.loads(repairs[-1]['messages'][1]['content'])
        self.assertEqual([w['results'] for w in last['web']], ['1. Docs for uvicorn bind 0.0.0.0 docker', '1. Docs for pytest fixture scope'])

    def test_without_the_research_zone_a_repair_is_not_offered_search(self):
        self.answers['repair'] = [{'action': 'search', 'diagnosis': 'x', 'query': 'q'},
                                  {'diagnosis': 'x', 'action': 'retry', 'steps': [{'id': 'again', 'objective': 'add show'}]}]
        self.request(['accepted', 'accepted', 'exhausted'])
        repairs = [b for s, b in self.bodies if s == 'repair']
        self.assertNotIn('look something up on the web', repairs[0]['messages'][0]['content'])
        self.assertIn('no searches left', repairs[1]['messages'][-1]['content'])
        self.assertEqual(engine.check_search({'query': 'see https://git.ts.vpn.lmgx.site/x'}, 2)[:28], 'the query names something pr')

    def test_the_final_check_sees_the_code_before_assets_and_is_told_what_did_not_fit(self):
        (self.repo / 'z.py').write_text('')
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'z'], check=True)
        base = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        (self.repo / 'a.css').write_text('x' * 500 + '\n')
        (self.repo / 'z.py').write_text('print(1)\n')
        (self.repo / 'b.py').write_text('y' * 5000 + '\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'c'], check=True)
        patch, omitted = engine.patch_view(self.repo, base, 1500)
        self.assertIn('+print(1)', patch)
        self.assertLess(patch.index('z.py'), patch.index('a.css'))  # code before stylesheets
        self.assertEqual(omitted, ['b.py'])
        self.assertEqual(engine.patch_limit({'models': {'m': {'args': {'c': 262144}}}}, 'm'), 393216)
        self.assertEqual(engine.patch_limit({'models': {}}, 'x'), engine.PATCH_LIMIT)
        self.assertEqual(engine.patch_limit({'models': {'m': {'args': {'c': 1000}}}}, 'm'), engine.PATCH_LIMIT)  # the floor
        (self.repo / '\u00e9.py').write_text('accent = 1\n')  # a non-ASCII name is shown, not dropped
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'e'], check=True)
        patch, omitted = engine.patch_view(self.repo, base, 10 ** 6)
        self.assertIn('+accent = 1', patch)
        self.assertEqual(omitted, [])

    def test_an_answer_cut_off_at_the_budget_is_asked_again_with_more_room(self):
        self.answers['final'] = ['CUT', 'CUT', FINAL]
        self.assertEqual(self.request()['status'], 'delivered')
        self.assertEqual([b['max_tokens'] for s, b in self.bodies if s == 'final'], [8192, 16384, 32768])
        self.assertEqual(len([b for s, b in self.bodies if s == 'final'][-1]['messages']), 2)  # no cut-off answer replayed

    def test_an_answer_that_never_fits_stops_with_a_reason(self):
        self.answers['final'] = ['CUT'] * 4
        with self.assertRaisesRegex(engine.EngineError, 'did not fit in 32768 tokens'):
            self.request()

    def test_another_request_is_refused_and_hybrid_roles_reach_client(self):
        self.request()
        with self.assertRaisesRegex(engine.EngineError, 'another request'):
            self.request(text='Something else')
        self.config = {'mode': 'hybrid', 'model': 'local-a', 'roles': {'planner': 'codex:gpt-6.1-sol'}}
        directory = self.root / 'other'
        seen = []
        def client(role, config):
            seen.append((role, config['model']))
            return FakeModel(self.answers, self.log, self.bodies)
        engine.run_request('x', self.repo, directory, config=self.config, registry=REGISTRY,
                           client_for=client, run_steps=self.run_steps())
        self.assertIn(('planner', 'codex:gpt-6.1-sol'), seen)


    def project(self, text='[project]\nname = "n"\ndependencies = []\n'):
        (self.repo / 'pyproject.toml').write_text(text)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'p'], check=True)

    def test_packages_missing_or_new_on_pypi_are_refused_and_the_planner_chooses_again(self):
        self.project()
        self.refused = {'flaskk'}
        self.answers['plan'] = [dict(PLAN, dependencies=['flaskk']), dict(PLAN, dependencies=['flask'])]
        record = engine.run_request('List the parts.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(), add_dependencies=True)
        self.assertEqual((record['status'], record['dependencies']), ('delivered', ['flask']))
        retry = [b for s, b in self.bodies if s == 'plan'][1]['messages'][-1]['content']
        self.assertIn('flaskk is not on PyPI', retry)

    def test_package_age_and_existence_rules(self):
        def fetch(name):
            days = {'old': 400, 'fresh': 10, 'edge': 91}
            if name == 'empty':
                return {'releases': {'1': []}}
            if name not in days:
                return None
            when = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days[name])).isoformat()
            return {'releases': {'1': [{'upload_time_iso_8601': when}], '0': [{'upload_time_iso_8601': '2099-01-01T00:00:00Z'}]}}
        self.assertIsNone(self.real_package_problems(['old>=1', 'Edge[extra]'], fetch=fetch))
        problem = self.real_package_problems(['fresh', 'ghost', 'empty'], fetch=fetch)
        for part in ('fresh first appeared on PyPI 10 days ago', 'ghost is not on PyPI', 'empty has no released files'):
            self.assertIn(part, problem)

    def test_packages_the_plan_needs_are_declared_before_the_steps_and_the_steps_are_told(self):
        self.project()
        self.answers['plan'] = dict(PLAN, dependencies=['flask>=3', 'pytest'])
        record = engine.run_request('List the parts.', self.repo, self.root / 'out', config=self.config, registry=REGISTRY,
                                    client_for=lambda role, local: FakeModel(self.answers, self.log, self.bodies),
                                    run_steps=self.run_steps(), add_dependencies=True)
        self.assertEqual((record['status'], record['dependencies']), ('delivered', ['flask>=3', 'pytest']))
        clone = self.root / 'out' / 'queue' / 'integration'
        self.assertIn('dependencies = ["flask>=3", "pytest"]', (clone / 'pyproject.toml').read_text())
        self.assertEqual(len(self.objectives), 5)
        for objective in self.objectives:
            self.assertIn('do not edit them. Third-party packages available: flask>=3, pytest.', objective)
        self.assertIn('Packages declared for the change: flask>=3, pytest', engine.show(self.root / 'out'))

    def test_without_permission_new_packages_become_one_question(self):
        self.answers['plan'] = dict(PLAN, dependencies=['flask'])
        record = self.request()
        self.assertEqual(record['status'], 'needs owner')
        self.assertIn('flask', record['outcome']['question'])
        self.assertEqual(self.objectives, [])

    def test_a_requirement_that_is_not_a_plain_package_is_refused(self):
        self.answers['plan'] = [dict(PLAN, dependencies=['flask; import os']), dict(PLAN, dependencies=['git+https://x/y'])]
        with self.assertRaisesRegex(engine.EngineError, 'PyPI requirement strings'):
            self.request()

    def test_declaring_keeps_what_is_there_and_refuses_what_it_cannot_edit(self):
        self.project('[project]\nname = "n"\ndependencies = ["Flask==3.0"]\n')
        self.assertEqual(engine.declare_dependencies(self.repo, ['flask', 'requests']), ['Flask==3.0', 'requests'])
        self.assertIn('dependencies = ["Flask==3.0", "requests"]', (self.repo / 'pyproject.toml').read_text())
        self.project('[project]\nname = "n"\ndependencies = [\n  "a",\n]\n')
        with self.assertRaisesRegex(engine.EngineError, 'safely; add them by hand: b'):
            engine.declare_dependencies(self.repo, ['b'])
        (self.repo / 'pyproject.toml').unlink()
        (self.repo / 'requirements.txt').write_text('a==1\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=T', '-c', 'user.email=t@local', 'commit', '-qm', 'r'], check=True)
        self.assertEqual(engine.declare_dependencies(self.repo, ['b']), ['a==1', 'b'])
        self.assertEqual((self.repo / 'requirements.txt').read_text(), 'a==1\nb\n')
    def test_only_the_project_table_is_edited_and_nothing_is_committed_twice(self):  # QA F1, F2
        hatch_first = '[tool.hatch.envs.test]\ndependencies = ["pytest"]\n\n[project]\nname = "n"\n'
        self.project(hatch_first)
        self.assertEqual(engine.declare_dependencies(self.repo, ['flask']), ['flask'])
        import tomllib
        parsed = tomllib.loads((self.repo / 'pyproject.toml').read_text())
        self.assertEqual((parsed['project']['dependencies'], parsed['tool']['hatch']['envs']['test']['dependencies']), (['flask'], ['pytest']))
        self.project('[project]\nname = "n"\ndependencies = [\n  "a",\n]\n\n[tool.hatch.envs.x]\ndependencies = ["y"]\n')
        with self.assertRaises(engine.EngineError):
            engine.declare_dependencies(self.repo, ['flask'])
        self.assertIn('dependencies = ["y"]', (self.repo / 'pyproject.toml').read_text())  # nothing written
        subprocess.run(['git', '-C', str(self.repo), 'checkout', '-q', '.'], check=True)
        self.project('[project]\nname = "n"\ndependencies = ["flask"]\n')
        count = lambda: subprocess.run(['git', '-C', str(self.repo), 'rev-list', '--count', 'HEAD'], capture_output=True, text=True).stdout
        before = count()
        self.assertEqual(engine.declare_dependencies(self.repo, ['Flask']), ['flask'])
        self.assertEqual(count(), before)

    def test_uncommitted_manifest_edits_are_never_swept_into_the_commit(self):  # QA F3
        self.project()
        (self.repo / 'pyproject.toml').write_text('[project]\nname = "mine"\ndependencies = []\n')
        with self.assertRaisesRegex(engine.EngineError, 'uncommitted'):
            engine.declare_dependencies(self.repo, ['flask'])


if __name__ == '__main__':
    unittest.main()


class QueueRunnerWait(unittest.TestCase):
    def test_the_queue_wait_follows_a_deadline_that_moves_and_stops_when_it_has_really_passed(self):
        from gflo.budget import BudgetExceeded
        with tempfile.TemporaryDirectory() as tmp:
            spec, config = Path(tmp) / 'spec.json', Path(tmp) / 'coder.json'
            spec.write_text(json.dumps({'steps': [{'id': 'a'}]})); config.write_text('{}')
            class Process:
                pid = 4242
                def __init__(self, finish_after):
                    self.waits, self.finish_after = [], finish_after
                    self.killed = False
                def wait(self, timeout=None):
                    self.waits.append(timeout)
                    if len(self.waits) <= self.finish_after and not self.killed:
                        raise subprocess.TimeoutExpired('queue', timeout)
                    return 0
            class Budget:  # the first wait's deadline passes, then a GPU pause moves it on
                def __init__(self, left):
                    self.left = iter(left)
                def remaining(self):
                    left = next(self.left)
                    if left <= 0:
                        raise BudgetExceeded('request wall deadline exhausted')
                    return left
            for finish_after, left, outcome in ((2, [5, 300, 300], 'done'), (5, [5, 3, 0], BudgetExceeded)):
                process = Process(finish_after)
                with mock.patch.object(engine.subprocess, 'Popen', return_value=process), \
                     mock.patch('gflo.budget.Budget.from_config', return_value=Budget(left)), mock.patch('os.killpg', side_effect=lambda *a: setattr(process, 'killed', True)) as kill:
                    run = engine.queue_runner(tmp, tmp)
                    if outcome == 'done':
                        self.assertEqual(run(spec, Path(tmp) / 'out', config)['steps'], 1)
                        self.assertEqual(process.waits[:2], [5, 60])  # re-read, and never longer than a minute
                        kill.assert_not_called()
                    else:
                        with self.assertRaises(BudgetExceeded):
                            run(spec, Path(tmp) / 'out', config)
                        kill.assert_called()
