"""The atom loop (ops/factory/loop.py, product decision 009): a fake master plans atoms, a fake change queue builds them
(an atom named in FAIL runs out of attempts), a fake final check decides. Real git repositories."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'factory'))
import loop  # noqa: E402

REGISTRY = {'models': {'local-a': {'reasoning': 'high'}}}
GIT = ['-c', 'user.name=t', '-c', 'user.email=t@t']


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *GIT, *args], check=True, capture_output=True, text=True).stdout.strip()


def atom(name, **changes):
    value = {'id': name, 'behaviour': f'app.{name}() returns {name!r}.', 'test_path': f'tests/atoms/test_{name}.py',
             'test_code': f'from app import {name}\n\ndef test_{name}():\n    assert {name}() == {name!r}\n',
             'files': ['app.py'], 'read': [], 'max_lines': 3}
    value.update(changes)
    return value


def plan(*names, acceptance=('the app answers',)):
    return json.dumps({'atoms': [atom(n) for n in names], 'acceptance': list(acceptance), 'not_covered': []})


class FakeQueue:
    """RUN_STEPS: clones the spec's repository into QUEUE/integration and commits one file per atom, stopping at the
    first atom in FAIL (status exhausted, with a run.log)."""

    def __init__(self, fail=()):
        self.fail, self.specs = set(fail), []

    def __call__(self, spec, queue_out, coder):
        spec = json.loads(Path(spec).read_text())
        self.specs.append(spec)
        queue_out = Path(queue_out)
        integration = queue_out / 'integration'
        subprocess.run(['git', 'clone', '-q', spec['repo'], str(integration)], check=True)
        done = {}
        for step in spec['steps']:
            if step['id'] in self.fail:
                done[step['id']] = {'status': 'exhausted', 'detail': 'Acceptance failed within the attempt budget', 'run': 'r1'}
                for n, text in ((1, 'first try'), (2, 'NEW FAILURE tests.test_views::test_services_list')):
                    attempt = queue_out.parent.parent / 'state' / 'r1' / 'attempts' / str(n)
                    attempt.mkdir(parents=True, exist_ok=True)
                    (attempt / 'verification.json').write_text(json.dumps({'checks': [{'output': text}]}))
                (queue_out / 'steps' / step['id']).mkdir(parents=True)
                (queue_out / 'steps' / step['id'] / 'run.log').write_text('NEW FAILURE tests.test_e2e::test_label\n')
                break
            (integration / f'{step["id"]}.txt').write_text(step['id'])
            git(integration, 'add', '-A')
            git(integration, 'commit', '-qm', step['id'])
            done[step['id']] = {'status': 'accepted', 'commit': git(integration, 'rev-parse', 'HEAD')}
        (queue_out / 'queue.json').write_text(json.dumps({'done': done}))
        return {'committed': sum('commit' in v for v in done.values()), 'steps': len(spec['steps'])}


class FakeFinal:
    def __init__(self, *decisions):
        self.decisions, self.briefs = list(decisions), []

    def request(self, path, body, timeout=0):
        brief = json.loads(body['messages'][1]['content'])
        self.briefs.append(brief)
        met = self.decisions.pop(0) == 'accept'
        return {'choices': [{'message': {'content': json.dumps({
            'decision': 'accept' if met else 'reject', 'summary': 'checked',
            'criteria': [dict(c, met=met, evidence='app.py') for c in brief['acceptance']]})}}]}


class LoopTests(unittest.TestCase):
    def test_planner_normalizes_only_unambiguous_estimates(self):
        schema = loop.plan_schema()['properties']['atoms']['items']
        self.assertEqual(schema['properties']['max_lines']['minimum'],1)
        for value in ('12',0,False,-1,'many'):
            answers = iter([json.dumps(dict(atoms=[atom('one',max_lines=value)],acceptance=['done'])),
                            plan('two')])
            result = loop.ask_plan(lambda *args: next(answers),'task',self.repo,self.root,
                                   lambda a: loop.check_plan(a,self.repo))
            self.assertEqual(result['atoms'][0]['max_lines'],12 if value=='12' else 3)

    def test_fixture_correction_keeps_request_and_updates_derived_checks(self):
        from unittest.mock import patch
        qa=FakeFinal('accept')
        plans=iter([plan('one',acceptance=['wrong']),plan('two',acceptance=['corrected'])])
        with patch.object(loop,'recheck_draft',return_value=None), patch.object(
                loop,'rejected_attempt',return_value=True), patch.object(
                loop.team,'review_test',return_value=dict(contradiction=True,line='old',reason='wrong')):
            result=loop.run('All original requirements',self.repo,self.root/'repair',
                            config={'model':'local-a'},registry=REGISTRY,run_steps=FakeQueue(fail={'one'}),
                            client_for=lambda *a:qa,plan=lambda *args:next(plans))
        self.assertEqual(result['plan']['acceptance'],['wrong'])
        self.assertEqual([x['criterion'] for x in qa.briefs[0]['acceptance']],
                         ['All original requirements','corrected'])
        self.assertEqual(result['verification']['criteria'],qa.briefs[0]['acceptance'])

    def test_local_atom_planner_uses_local_client_and_tracked_files(self):
        from unittest.mock import Mock
        (self.repo/'private.py').write_text('untracked')
        (self.repo/'catalog.py').write_text('omitted_content' * 10000)
        git(self.repo, 'add', 'catalog.py')
        git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-qm', 'catalog')
        planner = Mock()
        planner.request.return_value = {'choices':[{'message':{'content':plan('alpha')}}]}
        clients = {'planner':planner, 'qa':FakeFinal('accept')}
        record = loop.run('Make the app answer.', self.repo, self.root/'out',
                          config={'model':'local-a'},registry=REGISTRY,
                          run_steps=FakeQueue(), client_for=lambda role, config: clients[role])
        self.assertEqual(record['status'],'delivered')
        coder = json.loads((self.root/'out/coder-config.json').read_text())
        self.assertEqual(coder['worker'], 'pi')
        self.assertTrue(coder['atom_context'] and coder['scratch_python'])
        prompt = planner.request.call_args.args[1]['messages'][1]['content']
        self.assertIn('app.py',prompt)
        self.assertNotIn('private.py',prompt)
        self.assertIn('catalog.py',prompt)
        self.assertNotIn('omitted_content',prompt)
        self.assertIn('search, lines',prompt)
        self.assertIn('offline stdlib',prompt)
        self.assertNotIn('fixed public catalog',prompt)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.repo = self.root / 'repo'
        (self.repo / 'tests').mkdir(parents=True)
        (self.repo / 'app.py').write_text('')
        git(self.root, 'init', '-q', str(self.repo))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'base')
        self.prompts = []

    def run_loop(self, answers, queue, final):
        answers = list(answers)

        def planner(prompt, workspace, out):
            self.prompts.append((prompt, Path(workspace)))
            return answers.pop(0)
        config = {'model': 'local-a', 'budget_file': str(self.root / 'budget.json')}
        return loop.run('Make the app answer.', self.repo, self.root / 'out', config=config, registry=REGISTRY,
                        run_steps=queue, client_for=lambda role, local: final, plan=planner)

    def test_review_first_verified_failure_before_planner_replaces_work(self):
        from unittest.mock import patch
        queue = FakeQueue(fail={'one'})
        def run(*args):
            queue(*args)
            if len(queue.specs)==1:
                result = self.root/'state/r1/attempts/2/verification.json'
                result.write_text(json.dumps(dict(passed=False, checks=[
                    dict(exit_code=0), dict(exit_code=1, output='wrong expectation')],
                    candidate='abc')))
        def planner(prompt, workspace, out):
            self.prompts.append(prompt)
            return plan('one' if len(self.prompts)==1 else 'two')
        with patch.object(loop.team,'review_test',return_value=dict(
                contradiction=True,line="assert one() == 'one'",reason='incorrect example')) as review:
            result = loop.run('Build a tool.',self.repo,self.root/'out',
                config={'model':'local-a'},registry=REGISTRY,run_steps=run,
                client_for=lambda *a:FakeFinal('accept'),plan=planner)
        self.assertIn('incorrect example',self.prompts[1])
        self.assertEqual(result['status'],'delivered')
        review.assert_called_once()

    def test_recheck_only_identical_scope_intact_proposal_against_corrected_fixture(self):
        from gflo.runner import fingerprint
        state = self.root/'state'
        job = state/'run'
        attempt = job/'attempts/1'
        attempt.mkdir(parents=True)
        source = job/'workspace'
        source.mkdir()
        (source/'app.py').write_text('def one(): return "one"')
        old = atom('one')
        new = atom('two', test_code="def test_one(): assert True")
        prior = dict(atoms=[old],done={'one':{'run':'run'}})
        current = dict(atoms=[new],base=str(self.repo),after=dict(atom='one',fixture_review={'contradiction':True}))
        (attempt/'verification.json').write_text(json.dumps(dict(candidate=fingerprint(source),
            checks=[dict(exit_code=0),dict(exit_code=1)],passed=False)))
        draft = loop.recheck_draft(state,prior,current)
        self.assertEqual(draft['atom'],'two')
        self.assertIn('def one',draft['files']['app.py'])
        self.assertFalse(loop.recheck_draft(state,prior,dict(current,atoms=[old])))
        self.assertFalse(loop.recheck_draft(state,prior,dict(current,atoms=[atom('two',files=['other'])])))
        (source/'app.py').write_text('tampered')
        self.assertFalse(loop.recheck_draft(state,prior,current))

    def test_extra_round_only_for_reviewed_test_error(self):
        from unittest.mock import patch
        queue = FakeQueue(fail={'one','two','three','four'})
        def planner(prompt,workspace,out):
            self.prompts.append(prompt)
            return plan(['one','two','three','four'][len(self.prompts)-1])
        with patch.object(loop.team,'specialists'), patch.object(loop.team,'review_test',
                return_value=dict(contradiction=True,line='assert x',reason='invalid fixture')) as review:
            result = loop.run('Build a tool.',self.repo,self.root/'out',
                              config={'model':'local-a','specialists':True},registry=REGISTRY,
                              run_steps=queue,client_for=lambda *a:None,plan=planner)
        self.assertEqual(len(result['rounds']),4)
        self.assertEqual(result['status'],'stopped')
        self.assertIn('invalid fixture',self.prompts[3])
        self.assertIn('Previous failed fixture',self.prompts[3])
        review.assert_called_once()

    def test_one_late_integration_repair_then_stop_on_failure(self):
        from unittest.mock import patch
        calls = []
        def plan_round(prompt, workspace, out):
            calls.append(prompt)
            return plan(['one','two','three','four'][len(calls)-1])
        with patch.object(loop.team,'specialists'), patch.object(loop.team,'integration',
                return_value=dict(passed=False,output='incorrect result')), patch.object(
                loop.team,'diagnose_integration',return_value=dict(kind='implementation',reason='wrong API')) as review:
            record = loop.run('Build a tool.',self.repo,self.root/'out',
                              config={'model':'local-a','specialists':True},registry=REGISTRY,
                              run_steps=FakeQueue(fail={'one','two'}),client_for=lambda *a:None,plan=plan_round)
        self.assertIn('wrong API',calls[-1])
        self.assertEqual(len(calls),4)
        self.assertEqual(record['status'],'stopped')
        self.assertEqual(record['outcome']['stopped_at'],'integration test')
        review.assert_called_once()

    def test_handoffs_limit_context_to_interfaces(self):
        plan = [dict(id=name, behaviour='contract '+name, files=[name], test_code='private test')
                for name in ('api','other','handler','client')]
        plan[2]['read'] = ['api']
        plan[3]['read'] = ['handler']
        steps = loop.handoffs(plan,[{'criterion':'works'}])
        brief = steps[2]['handoff']
        self.assertEqual(brief['position'],3)
        self.assertEqual(brief['upstream'],[dict(id='api', contract='contract api')])
        self.assertEqual(brief['consumers'],[dict(id='client', contract='contract client')])
        self.assertNotIn('private test',str(brief))
        self.assertNotIn('handoff',plan[2])

    def test_bad_integration_fixture_stops_before_rewriting_work(self):
        from unittest.mock import patch
        for kind in ('fixture','environment'):
            with self.subTest(kind=kind), patch.object(loop.team,'specialists'), patch.object(
                    loop.team,'integration',return_value=dict(passed=False,output='bad probe')), patch.object(
                    loop.team,'diagnose_integration',return_value=dict(kind=kind,reason='test issue')) as review:
                calls=[]
                def planner(prompt,workspace,out):
                    calls.append(prompt)
                    return plan('step'+str(len(calls)))
                record=loop.run('Build a tool.',self.repo,self.root/kind,
                                config={'model':'local-a','specialists':True},registry=REGISTRY,
                                run_steps=FakeQueue(),client_for=lambda *a:None,plan=planner)
                self.assertEqual(len(calls),1)
                review.assert_called_once()
                self.assertEqual(record['status'],'stopped')
                self.assertEqual(record['outcome']['evidence']['diagnosis']['kind'],kind)
                with self.assertRaises(ValueError):
                    loop.team.release_check(record,'head')

    def test_independent_probe_failure_replans_before_qa(self):
        from unittest.mock import Mock, patch
        designer = Mock()
        designer.request.return_value = {'choices':[{'message':{'content':'{"probe":"assert True"}'}}]}
        qa = FakeFinal('accept')
        calls = []
        def planner(prompt, workspace, out):
            calls.append(prompt)
            return plan('alpha' if len(calls)==1 else 'repair')
        def verify(work, code, image):
            import hashlib
            return dict(passed=len(calls)>1,output='incorrect result',
                        digest=hashlib.sha256(code.encode()).hexdigest())
        with patch.object(loop.team,'verify',side_effect=verify), patch.object(
                loop.team,'diagnose_integration',return_value=dict(kind='implementation',reason='wrong API')):
            record = loop.run('Build a tool.', self.repo, self.root/'out',
                              config={'model':'local-a','specialists':True},registry=REGISTRY,
                              run_steps=FakeQueue(), client_for=lambda role, config:
                              {'test_designer':designer,'qa':qa}[role],plan=planner)
        self.assertIn('incorrect result',calls[1])
        self.assertNotIn('assert True',calls[0])
        self.assertEqual(len(qa.briefs),1)
        self.assertTrue(qa.briefs[0]['integration_test']['passed'])
        self.assertEqual(loop.team.release_check(record,record['verification']['commit']),'verified')

    def test_atoms_accepted_and_checked_deliver_the_integration_clone(self):
        record = self.run_loop([plan('alpha', 'beta')], FakeQueue(), FakeFinal('accept'))
        self.assertEqual(record['status'], 'delivered')
        clone = Path(record['integration'])
        self.assertEqual(record['verification']['commit'], git(clone, 'rev-parse', 'HEAD'))
        self.assertEqual(sorted(record['steps']['done']), ['alpha', 'beta'])
        self.assertIn('Make the app answer.', self.prompts[0][0])

    def test_a_failed_atom_goes_back_to_the_planner_with_its_evidence_and_only_the_rest_is_redone(self):
        queue = FakeQueue(fail={'beta'})
        record = self.run_loop([plan('alpha', 'beta', 'gamma'), plan('beta_split', 'gamma_two')], queue, FakeFinal('accept'))
        self.assertEqual(record['status'], 'delivered')
        revise, workspace = self.prompts[1]
        self.assertIn('NEW FAILURE tests.test_e2e::test_label', revise)
        self.assertIn('NEW FAILURE tests.test_views::test_services_list', revise)  # the last attempt's failing tests
        self.assertNotIn('first try', revise)
        self.assertIn('Accepted so far: alpha', revise)
        self.assertIn('"not_reached"', revise)
        # the second round builds on the first round's accepted work, with the new atoms only
        self.assertEqual(workspace, self.root / 'out' / 'queue' / 'integration')
        self.assertEqual(queue.specs[1]['repo'], str(workspace))
        self.assertEqual([s['id'] for s in queue.specs[1]['steps']], ['beta_split', 'gamma_two'])
        self.assertEqual(sorted(record['steps']['done']), ['alpha', 'beta', 'beta_split', 'gamma_two'])
        self.assertTrue((Path(record['integration']) / 'alpha.txt').exists())

    def test_the_planner_knows_the_deploy_manifest_and_a_refused_one_comes_back_with_every_field(self):
        # gflo#4 (2026-12-14): a new project's deploy.json was refused one field per round (start, command, port) until
        # the revisions ran out
        (self.repo / 'deploy.json').write_text(json.dumps({'app': 'countdown', 'start': 'python3 app.py'}))
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'manifest')
        self.run_loop([plan('alpha'), plan('beta'), plan('gamma')], FakeQueue(), FakeFinal('accept'))
        self.assertIn('"port": 8000', self.prompts[0][0])
        revise = self.prompts[1][0]
        self.assertIn('deploy.json \\"command\\" must be a list', revise)
        self.assertIn('deploy_manifest_format', revise)
        self.assertIn('\\"smoke\\"', revise)

    def test_failed_uncommitted_path_is_available_for_a_revised_test(self):
        retry = json.loads(plan('second'))
        retry['atoms'][0]['test_path'] = atom('first')['test_path']
        record = self.run_loop([plan('first'),json.dumps(retry)],FakeQueue(fail={'first'}),FakeFinal('accept'))
        self.assertEqual(record['status'],'delivered')
        self.assertEqual(len(record['rounds']),2)
        self.assertIn(loop.CONTRACT,self.prompts[0][0])
        self.assertIn(loop.CONTRACT,loop.FINAL)
        self.assertIn(loop.CONTRACT,loop.FINAL_READ)

    def test_a_revision_may_not_reuse_an_atom_it_replaces(self):
        record = self.run_loop([plan('alpha', 'beta'), plan('beta'), plan('beta_two')], FakeQueue(fail={'beta'}),
                               FakeFinal('accept'))
        self.assertEqual(record['status'], 'delivered')
        self.assertIn('already used', self.prompts[2][0])

    def test_local_review_binds_ids_without_retyping_criteria(self):
        criteria = [dict(id='A1',criterion='Preserve Unicode “ß” and exact whitespace')]
        item = dict(id='A1',met=True,evidence='parser.py:10')
        answer = dict(decision='accept',criteria=[item.copy()])
        self.assertIsNone(loop.validate_local_review(answer,criteria))
        self.assertEqual(answer['criteria'][0]['criterion'],criteria[0]['criterion'])
        for bad in ([item,item], [], [dict(item,id='A2')], [dict(item,id=[])],
                    [dict(item,evidence=' ')], [dict(item,met=False)], [dict(item,criterion='other')]):
            self.assertTrue(loop.validate_local_review(dict(answer,criteria=bad),criteria))

    def test_unmet_criteria_are_revised_and_the_loop_stops_after_its_revisions(self):
        final = FakeFinal('reject', 'reject', 'reject')
        record = self.run_loop([plan('alpha'), plan('beta'), plan('gamma')], FakeQueue(), final)
        self.assertEqual(record['status'], 'rejected')
        self.assertEqual(len(record['rounds']), loop.MAX_REVISIONS + 1)
        self.assertIn('"unmet"', self.prompts[1][0])
        self.assertEqual(record['outcome']['stopped_at'], 'final check')
        self.assertEqual(len(final.briefs), 3)  # each new head is checked again

    def test_a_reading_final_check_sees_the_whole_repository_and_decides(self):
        seen = []

        def inspect(prompt, workspace, out):
            seen.append((prompt, Path(workspace)))
            brief = json.loads(prompt[prompt.rindex('\n\n{') + 2:])
            return json.dumps({'decision': 'accept', 'summary': 'ok', 'criteria': [
                dict(c, met=True, evidence='app.py:1') for c in brief['acceptance']]})
        config = {'model': 'local-a', 'budget_file': str(self.root / 'budget.json')}
        record = loop.run('Make the app answer.', self.repo, self.root / 'out', config=config, registry=REGISTRY,
                          run_steps=FakeQueue(), client_for=lambda role, local: FakeFinal(), inspect=inspect,
                          plan=lambda prompt, workspace, out: plan('alpha'))
        self.assertEqual(record['status'], 'delivered')
        prompt, workspace = seen[0]
        self.assertEqual(workspace, Path(record['integration']))  # it reads the result, not a patch
        self.assertIn('alpha.txt', prompt)  # the changed files are named
        self.assertIn('files the change did not touch', prompt)

    def test_a_re_check_asks_only_the_unmet_criteria_against_their_evidence_and_new_problems_are_follow_ups(self):
        briefs = []

        def inspect(prompt, workspace, out):
            brief = json.loads(prompt[prompt.rindex('\n\n{') + 2:])
            briefs.append((prompt, brief))
            if len(briefs) == 1:  # first check: 'fast' is unmet
                return json.dumps({'decision': 'reject', 'summary': 'one gap', 'criteria': [
                    dict(c, met=c['criterion'] != 'fast', evidence='slow at app.py:1') for c in brief['acceptance']]})
            return json.dumps({'decision': 'accept', 'summary': 'fixed', 'follow_ups': ['a new edge case in app.py:2'],
                               'criteria': [dict(c, met=True, evidence='app.py:3') for c in brief['acceptance']]})
        config = {'model': 'local-a', 'budget_file': str(self.root / 'budget.json')}
        answers = [plan('alpha', acceptance=('answers', 'fast')), plan('beta')]
        record = loop.run('Make the app answer.', self.repo, self.root / 'out', config=config, registry=REGISTRY,
                          run_steps=FakeQueue(), client_for=lambda role, local: FakeFinal(), inspect=inspect,
                          plan=lambda prompt, workspace, out: answers.pop(0))
        self.assertEqual(record['status'], 'delivered')
        prompt, brief = briefs[1]
        self.assertEqual([c['criterion'] for c in brief['acceptance']], ['fast'])  # the met one is not asked again
        self.assertEqual(brief['earlier'], [{'id': 'A2', 'evidence': 'slow at app.py:1'}])
        self.assertIn('Do not hunt for further cases', prompt)
        self.assertEqual([(c['id'], c['met']) for c in record['final']['criteria']], [('A1', True), ('A2', True)])
        self.assertEqual(record['follow_ups'], ['a new edge case in app.py:2'])
        import request
        (self.root / 'run' / 'engine').mkdir(parents=True)
        (self.root / 'run' / 'engine' / 'record.json').write_text((self.root / 'out' / 'record.json').read_text())
        self.assertIn('a new edge case in app.py:2', request.pr_body('#1', self.root / 'run'))

    def test_a_reading_check_gets_a_code_map_and_the_change_inside_git_so_nothing_is_committed(self):
        (self.repo / 'app.py').write_text('import os\n\nclass Door:\n    def open(self):\n        return 1\n')
        git(self.repo, 'commit', '-qam', 'door')
        base = git(self.repo, 'rev-parse', 'HEAD~1')
        text = loop.orient(self.repo, base)
        self.assertIn('.git/gflo/change.diff', text)
        self.assertIn('no git', text)
        listing = (self.repo / '.git' / 'gflo' / 'map.txt').read_text()
        self.assertIn('app.py (5 lines)', listing)
        self.assertIn('  3: class Door:', listing)
        self.assertIn('  4: def open(self):', listing)
        self.assertIn('+class Door:', (self.repo / '.git' / 'gflo' / 'change.diff').read_text())
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')  # nothing to commit or push
        self.assertNotIn('change.diff', loop.orient(self.repo))  # a planner gets the map only
        self.assertEqual(loop.orient(self.root), '')  # not a repository: nothing written, nothing said

    def test_the_latest_earlier_attempt_and_its_failure_survive_the_cut(self):
        old = [{'run': str(n), 'plan': ['x' * 300] * 8, 'outcome': 'rejected'} for n in range(1, 4)]
        latest = {'run': '4', 'plan': ['y' * 300] * 8, 'outcome': 'stopped',
                  'checks': 'CI / test: failure; FAILED tests/test_app.py::test_needs_non_root'}
        config = {'model': 'local-a', 'budget_file': str(self.root / 'budget.json')}
        loop.run('Make the app answer.', self.repo, self.root / 'out', config=config, registry=REGISTRY,
                 run_steps=FakeQueue(), client_for=lambda role, local: FakeFinal('accept'), earlier=old + [latest],
                 plan=lambda prompt, workspace, out: self.prompts.append(prompt) or plan('alpha'))
        self.assertIn('test_needs_non_root', self.prompts[0])
        self.assertLess(self.prompts[0].index('"run": "4"'), self.prompts[0].index('"run": "1"')
                        if '"run": "1"' in self.prompts[0] else len(self.prompts[0]))

    def test_revisions_go_on_while_each_final_check_finds_fewer_criteria_unmet(self):
        class Shrinking(FakeFinal):  # 3, 2, 1 criteria unmet, then none
            def request(self, path, body, timeout=0):
                brief = json.loads(body['messages'][1]['content'])
                unmet = 3 - len(self.briefs)
                self.briefs.append(brief)
                return {'choices': [{'message': {'content': json.dumps({
                    'decision': 'reject' if unmet > 0 else 'accept', 'summary': 'checked',
                    'criteria': [dict(c, met=i >= unmet, evidence='app.py') for i, c in enumerate(brief['acceptance'])]})}}]}
        criteria = ('one', 'two', 'three')
        answers = [plan(n, acceptance=criteria) for n in ('alpha', 'beta', 'gamma', 'delta')]
        record = self.run_loop(answers, FakeQueue(), Shrinking())
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(len(record['rounds']), 4)  # past MAX_REVISIONS: each check found fewer unmet
        self.assertEqual([c['unmet'] for c in record['unmet_counts']], [3, 2, 1])

    def test_large_plan_reaches_final_verifier_with_every_criterion(self):
        names = [f'step{i}' for i in range(13)]
        wanted = [f'criterion {i} '+('detail '*35) for i in range(18)]
        answer = json.loads(plan(*names,acceptance=wanted))
        self.assertIsNone(loop.check_plan(answer,self.repo))
        handoff = loop.handoffs(answer['atoms'],[dict(criterion=c) for c in wanted])
        self.assertEqual(handoff[-1]['handoff']['outcomes'],wanted)
        final = FakeFinal('accept')
        record = self.run_loop([json.dumps(answer)],FakeQueue(),final)
        self.assertEqual(record['status'],'delivered')
        self.assertEqual(len(record['steps']['done']),len(names))
        self.assertEqual([c['criterion'] for c in record['verification']['criteria']],wanted)

    def test_source_picker_constrains_decoding_to_indexed_files(self):
        from unittest.mock import Mock
        client = Mock()
        client.request.return_value = {'choices':[{'message':{'content':'{"paths":["z.py"]}'}}]}
        paths = loop.select_sources(client, dict(model='local-a'), 'test', {'z.py':[], 'a.py':[]})
        self.assertEqual(paths, ['z.py'])
        fmt = client.request.call_args.args[1]['response_format']
        items = fmt['json_schema']['schema']['properties']['paths']['items']
        self.assertEqual(items['enum'], ['a.py', 'z.py'])

    def test_plan_contract_and_combined_correction(self):
        from unittest.mock import Mock
        client = Mock()
        client.request.return_value = {'choices':[{'message':{'content':plan('alpha')}}]}
        planner = loop.local_planner(dict(model='local-a',structured_plan=True),lambda *args:client)
        planner('plan',self.repo,self.root/'out')
        fmt = client.request.call_args.args[1]['response_format']
        self.assertEqual(fmt['type'],'json_schema')
        schema = fmt['json_schema']['schema']
        self.assertIn('acceptance',schema['required'])
        self.assertNotIn('maxItems',schema['properties']['atoms'])
        self.assertEqual(schema['properties']['acceptance']['items'],dict(type='string'))
        problem = loop.check_plan(dict(atoms=[atom('bad',behaviour='')]),self.repo)
        self.assertIn('behaviour',problem)
        self.assertIn('acceptance',problem)

    def test_a_plan_without_acceptance_criteria_is_asked_again(self):
        bare = json.dumps({'atoms': [atom('alpha')]})
        record = self.run_loop([bare, plan('alpha')], FakeQueue(), FakeFinal('accept'))
        self.assertEqual(record['status'], 'delivered')
        self.assertIn('"acceptance" must be a list', self.prompts[1][0])
        self.assertIn('"id": "alpha"', self.prompts[1][0])  # its own answer comes back to be corrected, not re-planned

    def test_a_rerun_continues_from_the_record_without_planning_again(self):
        self.run_loop([plan('alpha')], FakeQueue(), FakeFinal('accept'))
        record = self.run_loop([], FakeQueue(), FakeFinal())
        self.assertEqual(record['status'], 'delivered')
        self.assertEqual(len(self.prompts), 1)

    def test_a_delivered_loop_record_gives_the_pull_request_its_request_criteria_and_steps(self):
        import request
        self.run_loop([plan('alpha', 'beta', acceptance=('the app answers alpha',))], FakeQueue(), FakeFinal('accept'))
        (self.root / 'run' / 'engine').mkdir(parents=True)
        (self.root / 'run' / 'engine' / 'record.json').write_text((self.root / 'out' / 'record.json').read_text())
        body = request.pr_body('#1', self.root / 'run')
        self.assertIn('**What was asked:** Make the app answer.', body)
        self.assertIn('the app answers alpha', body)
        self.assertIn('1. app.alpha() returns', body)
        self.assertIn('atom loop', body)
        self.assertNotIn('a review', body)

    def test_a_queue_that_never_started_stops_for_the_factory_not_the_planner(self):
        def no_queue(spec, queue_out, coder):
            return {'committed': 0, 'steps': 1}
        record = self.run_loop([plan('alpha')], no_queue, FakeFinal())
        self.assertEqual((record['status'], record['outcome']['stopped_at']), ('stopped', 'queue did not start'))
        self.assertEqual(len(self.prompts), 1)  # no revision spent on it

    def test_revised_atoms_join_the_plan_s_steps(self):
        record = self.run_loop([plan('alpha', 'beta'), plan('beta_two')], FakeQueue(fail={'beta'}), FakeFinal('accept'))
        self.assertEqual([s['id'] for s in record['plan']['steps']], ['alpha', 'beta', 'beta_two'])
        self.assertEqual(record['intent']['acceptance'], ['the app answers'])


if __name__ == '__main__':
    unittest.main()
