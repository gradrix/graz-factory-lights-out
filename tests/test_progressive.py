"""Real Git snapshots and loop persistence, simulated model/tool boundaries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_loop import git, plan, FakeQueue, FakeFinal, REGISTRY, loop
import factory_bench
import progressive
import solo
from gflo import pi_atom


class Progressive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/'repo'
        factory_bench.seed(self.repo)
        self.config = dict(model='local-a')
        self.out = self.root/'engine'
        self.queue = FakeQueue()
        self.final = FakeFinal('accept')
        self.planner = Mock(return_value=plan('second'))

    @staticmethod
    def edit(worker, root, *args, **kwargs):
        (root/'app.py').write_text((root/'app.py').read_text() + '\ndef added(): return 42\n')
        (root/'tests/test_added.py').write_text('import app\n\ndef test_added():\n    assert app.added()==42')

    def attempt(self, edit=None):
        with patch.object(progressive, 'solve', side_effect=edit or self.edit), patch.object(progressive, 'prepare'), \
                patch.object(progressive, 'validate_project'), patch.object(progressive, 'Sandbox'), patch.object(progressive, 'ModelWorker'):
            return progressive.attempt(self.repo, 'add function', self.config, self.root/'env', Mock())

    def test_scoped_replay_and_stale_input(self):
        answer, draft = self.attempt()
        self.assertEqual(git(self.repo,'status','--porcelain'), '')
        atom = answer['atoms'][0]
        task = dict(atom=atom)
        worker = Mock(config=dict(model='local-a',initial_candidate=draft))
        test = self.repo/atom['test_path']
        def run():
            return pi_atom.AtomWorker._attempt(worker,self.repo,task,[],Mock(),1)
        test.write_text('other')
        with self.assertRaisesRegex(ValueError, 'specification'):
            run()
        test.write_text(atom['test_code'])
        self.assertEqual(run()['turns'], 0)
        self.assertEqual((self.repo/'app.py').read_text(),draft['files']['app.py'])
        worker.request.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'base changed'):
            run()

    def test_unsafe_or_incomplete_changes(self):
        for action in (lambda r: (r/'tests/test_version.py').unlink(),
                       lambda r: (r/'tests/test_version.py').write_text('pass'),
                       lambda r: (r/'tests/test_more.py').write_text('pass'),
                       lambda r: (r/'tests/test_added.py').unlink(),
                       lambda r: (r/'app.py').unlink(),
                       lambda r: (r/'conftest.py').touch(),
                       lambda r: (r/'.config.py').touch(),
                       lambda r: (r/'README.md').touch(),
                       lambda r: (r/'link.py').symlink_to(self.repo/'app.py'),
                       lambda r: (r/'folder').symlink_to(self.repo),
                       lambda r: (r/'copy.py').hardlink_to(r/'app.py'),
                       lambda r: (r/'new.py').write_bytes(b'\xff'),
                       lambda r: (r/'big.py').write_text('x'*(progressive.atoms.FILE_BYTES+1)),
                       lambda r: [(r/f'm{i}.py').touch() for i in range(3)]):
            def change(worker, root, *args, **kwargs):
                self.edit(worker, root)
                action(root)
            with self.subTest(line=action.__code__.co_firstlineno), self.assertRaises(progressive.NeedsPlan):
                self.attempt(change)
        self.assertEqual(git(self.repo,'status','--porcelain'), '')

    def test_large_or_deployment_project_skips_before_environment(self):
        for path, content in [('many.py', '#x\n'*45000), ('deploy.json', '{}')]:
            (self.repo/path).write_text(content)
            git(self.repo,'add','.')
            git(self.repo,'commit','-qm',path)
            with patch.object(progressive,'prepare') as prepare, self.assertRaises(progressive.NeedsPlan):
                progressive.attempt(self.repo,'request',self.config,self.root,Mock())
            prepare.assert_not_called()
            git(self.repo,'reset','--hard','HEAD^')

    def drive(self, **kw):
        with patch.object(loop,'local_planner',return_value=self.planner):
            return loop.run('add function',self.repo,self.out,config=self.config,registry=REGISTRY,
                            client_for=lambda *args:self.final,run_steps=self.queue,progressive=True,
                            environment_store=self.root/'env', **kw)

    def test_resume_and_acceptance(self):
        with patch.object(progressive,'attempt',return_value=self.attempt()) as attempt:
            self.drive()
            result = self.drive()
        self.assertEqual(result['route']['mode'],'pi')
        self.assertEqual(attempt.call_count,1)
        self.planner.assert_not_called()
        self.assertEqual(result['verification']['version'],2)
        self.assertEqual(self.final.briefs[0]['acceptance'][0]['criterion'],'add function')
        self.assertEqual(len(self.final.briefs),1)
        self.assertEqual(result['status'],'delivered')

    def test_rejection_replans_without_replay(self):
        self.final = FakeFinal('reject','accept')
        self.repair()

    def test_exhaustion_replans_without_replay(self):
        self.queue = FakeQueue(['direct'])
        self.repair()

    def repair(self):
        with patch.object(progressive,'attempt',return_value=self.attempt()):
            result = self.drive()
        self.assertEqual(result['status'],'delivered')
        self.assertEqual(result['progressive']['status'],'escalated')
        self.assertEqual(len(self.queue.specs),2)
        self.assertNotIn('initial_candidate',json.loads((self.out/'coder-config.json').read_text()))
        self.assertEqual(self.planner.call_count,1)

    def test_prior_attempt_keeps_plan_first(self):
        with patch.object(progressive,'attempt') as attempt:
            result=self.drive(earlier=[dict(outcome='failed')])
        self.assertEqual(result['route']['reason'],'previous_attempt')
        attempt.assert_not_called()
        self.planner.assert_called_once()

    def test_help_reaches_planner(self):
        with patch.object(progressive,'attempt',side_effect=progressive.NeedsPlan('help','missing schema')):
            result = self.drive()
        self.assertEqual(result['progressive']['reason'],'help')
        self.assertIn('missing schema',self.planner.call_args.args[0])
        self.planner.assert_called_once()

    def test_interruption_does_not_repeat_attempt_or_hide_infrastructure_failure(self):
        with patch.object(progressive,'attempt',side_effect=TimeoutError) as attempt:
            with self.assertRaises(TimeoutError):
                self.drive()
            result = self.drive()
        attempt.assert_called_once()
        self.assertEqual(result['progressive']['reason'],'interrupted')

    def test_pi_handoff_limits(self):
        for event, reason in [(dict(op='tool',name='request_help'), 'requested'),
                              (dict(op='model',results=[]),'turn limit'), (dict(op='done'),'public checks')]:
            def agent(*args):
                while True:
                    yield event
            worker = Mock()
            worker.sandbox.execute.return_value = dict(exit_code=1,output='failed')
            with self.subTest(reason=reason), patch.object(solo,'pi',agent), self.assertRaisesRegex(solo.NeedsPlan,reason):
                solo.solve(worker,self.repo,'request',Mock(),turn_limit=0)

    def test_self_authored_test_green_on_base_requires_revision(self):
        def queue(spec, folder, coder):
            FakeQueue()(spec, folder, coder)
            if folder.name == 'queue':
                (folder/'queue.json').write_text(json.dumps(dict(done={'direct':{'status':'already satisfied'}})))
        self.queue = queue
        with patch.object(progressive,'attempt',return_value=self.attempt()):
            result = self.drive()
        self.assertIn('test passed before implementation', self.planner.call_args.args[0])
        self.assertEqual(len(result['rounds']),2)
        self.assertEqual(len(self.final.briefs),1)

    def test_no_hidden_or_untracked_context(self):
        (self.repo/'.private.py').write_text('token')
        git(self.repo,'add','.')
        git(self.repo,'commit','-qm','hidden')
        (self.repo/'untracked.py').write_text('token')
        def check(worker,root,*args,**kwargs):
            self.assertFalse(any((root/key).exists() for key in ['.git','.private.py','untracked.py']))
            self.edit(worker,root)
        self.attempt(check)

    def test_low_remaining_time_returns_control_to_planner(self):
        def check(worker, root, *args, **kwargs):
            kwargs['checkpoint']()
        with patch.object(progressive.Budget,'from_config') as budget, self.assertRaisesRegex(progressive.NeedsPlan,'time'):
            budget.return_value.remaining.side_effect = [100,49]
            self.attempt(check)

    def test_paired_trial_reverses_order_and_counts_failed_escalations(self):
        cases = [dict(id='case',request='add function',oracle='assert 42')]
        rows = factory_bench.schedule(cases,2,'progressive')
        self.assertEqual([r['arm'] for r in rows],['basic','progressive','progressive','basic'])
        data = [dict(r,tokens=50,active_seconds=10,unmetered=0,status=s)
                for r,s in zip(rows,['verified','error','verified','verified'])]
        result = factory_bench.summary(data,'progressive')
        self.assertEqual(result['pairs']['basic_only'],1)
        self.assertEqual(result['progressive']['tokens_per_success'],100)
        self.assertEqual(factory_bench.summary(data[:1],'progressive')['pairs']['incomplete'],1)

    def test_worker_blocker_only_escalates_after_failed_verification(self):
        from gflo.runner import Factory
        (self.root/'acceptance').mkdir()
        (self.root/'acceptance/check.py').write_text('pass')
        path = self.root/'task.json'
        path.write_text(json.dumps(dict(repo=str(self.repo),objective='extend',
            acceptance=str(self.root/'acceptance'),checks=[['pytest']],max_attempts=2,atom={'id':'blocked'})))
        for passed in (True,False):
            worker = Mock(return_value=dict(escalate_blocked=True,request_context={'need':'contract','evidence':'conflict'}))
            verify = Mock(return_value=dict(passed=passed,checks=[]))
            factory = Factory(self.root/str(passed),worker,verify)
            run = factory.create(path)
            for _ in range(2):
                result = factory.resume(run)
                self.assertEqual(result['status'],'accepted' if passed else 'exhausted')
            worker.assert_called_once()
            verify.assert_called_once()
