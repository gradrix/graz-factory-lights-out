"""Request → steps engine (unit 26b, ops/factory/engine.py): a fake model drives a 3-step request end to end through
the real change queue (with the queue tests' stand-in for `gflo run`); a failing step stops integration; the record
replays the run; a rerun continues without asking the model again."""
import json
import subprocess
import sys
import tempfile
import unittest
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
FINAL = {'criteria': [{'criterion': 'notes.txt names parse, store and show', 'met': True, 'evidence': 'notes.txt:2-4'}],
         'decision': 'accept', 'summary': 'The notes now list all three parts.'}


class FakeModel:
    """Answers by stage (recognised from the system prompt); records every request it was sent."""

    def __init__(self, answers, log):
        self.answers, self.log = answers, log

    def request(self, path, body, timeout=None):
        system = body['messages'][0]['content']
        stage = 'intent' if system == engine.INTENT else 'plan' if system == engine.PLAN else 'final'
        self.log.append((stage, body['model'], body['reasoning_effort']))
        answer = self.answers[stage]
        content = answer.pop(0) if isinstance(answer, list) else answer
        return {'choices': [{'message': {'content': content if isinstance(content, str) else json.dumps(content)}}]}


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
        self.answers = {'intent': INTENT, 'plan': PLAN, 'final': FINAL}
        self.config = {'model': 'local-a', 'review_model': 'local-b'}

    def run_steps(self, verdicts=()):
        verdicts = iter(verdicts)

        def build(repo, objective, out):
            out.mkdir(parents=True)
            (out / 'task.json').write_text(json.dumps({'repo': str(repo), 'objective': objective}))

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
                                  client_for=lambda role, local: FakeModel(self.answers, self.log),
                                  run_steps=self.run_steps(verdicts))

    def test_a_three_step_request_is_delivered_end_to_end(self):
        record = self.request()
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(record['steps']['committed'], 3)
        clone = self.root / 'out' / 'queue' / 'integration'
        self.assertEqual((clone / 'notes.txt').read_text(), 'base\nadd parse\nadd store\nadd show\n')
        self.assertIn('+add show', (self.root / 'out' / 'queue' / 'feature.patch').read_text())
        # each stage at its role slot: intent and plan with the coder's model, final acceptance with the reviewer
        self.assertEqual(self.log, [('intent', 'local-a', 'high'), ('plan', 'local-a', 'high'), ('final', 'local-b', 'low')])
        self.assertEqual((self.coder_config['model'], self.coder_config['review_model']), ('local-a', 'local-b'))
        self.assertEqual((self.repo / 'notes.txt').read_text(), 'base\n')  # the source repository is only read

    def test_a_failing_step_stops_integration_and_the_final_check_is_not_asked(self):
        record = self.request(verdicts=['accepted', 'exhausted'])
        self.assertEqual((record['status'], record['outcome']['stopped_at']), ('stopped', 'store'))
        clone = self.root / 'out' / 'queue' / 'integration'
        self.assertEqual((clone / 'notes.txt').read_text(), 'base\nadd parse\n')
        self.assertNotIn('final', [stage for stage, *_ in self.log])

    def test_the_record_replays_the_run_and_a_rerun_does_not_ask_again(self):
        self.request()
        text = engine.show(self.root / 'out')
        for expected in ('# Request: delivered', 'Notes list the three parts.', '1. `parse`: add parse',
                         '3 of 3 committed.', 'Decision: accept', 'met: notes.txt names parse'):
            self.assertIn(expected, text)
        stages = [json.loads(line)['stage'] for line in (self.root / 'out' / 'events.jsonl').read_text().splitlines()]
        self.assertEqual(stages, ['request', 'intent', 'plan', 'steps', 'final', 'outcome'])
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
        self.answers['final'] = [unmet, dict(unmet, decision='reject', summary='Show is missing.')]
        record = self.request()
        self.assertEqual(record['status'], 'rejected')

    def test_another_request_in_the_same_directory_is_refused_and_hybrid_waits_for_26d(self):
        self.request()
        with self.assertRaisesRegex(engine.EngineError, 'another request'):
            self.request(text='Something else')
        self.config = {'mode': 'hybrid', 'model': 'local-a', 'roles': {'planner': 'codex:gpt-6.1-sol'}}
        directory = self.root / 'other'
        with self.assertRaisesRegex(engine.EngineError, '26d'):
            engine.run_request('x', self.repo, directory, config=self.config, registry=REGISTRY,
                               client_for=lambda role, local: FakeModel(self.answers, self.log), run_steps=self.run_steps())


if __name__ == '__main__':
    unittest.main()
