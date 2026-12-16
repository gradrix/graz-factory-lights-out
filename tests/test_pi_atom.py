import subprocess
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gflo.pi_atom import AtomWorker


class AtomSession(unittest.TestCase):
    def test_public_reference_never_sends_search_or_custom_urls(self):
        from unittest.mock import patch
        from gflo.public_docs import lookup
        cache = {}
        with patch('gflo.public_docs.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, 'private term here')
            for ref in ('http://localhost/', 'python.json?private', 'file:///etc/passwd'):
                self.assertIn('error', lookup(dict(reference=ref, find=''), cache))
            run.assert_not_called()
            for word in ('private term', 'here'):
                result = lookup(dict(reference='python.json', find=word), cache)
                self.assertIn(word, result['untrusted_text'])
            run.assert_called_once()
            cmd = run.call_args.args[0]
            self.assertIn('--network=gflo-research', cmd)
            self.assertIn('https://docs.python.org/3/library/json.html', cmd)
            self.assertNotIn('private', str(cmd))
            for ref in ('python.os', 'python.csv', 'python.io'):
                result = lookup(dict(reference=ref, find=''), cache)
            self.assertIn('error', result)
            self.assertEqual(run.call_count, 3)

    def test_no_host_access_or_network(self):
        from gflo.pi_atom import container
        cmd = container('test', 'sha256:example')
        for flag in ['--rm', '--read-only', '--network=none', '--user=65534:65534',
                     '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pull=never']:
            self.assertIn(flag, cmd)
        self.assertFalse(any(flag.startswith(('--mount', '--volume', '--env', '-v', '-e')) for flag in cmd))

    def test_scoped_tools_and_independent_check(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'workspace'
            root.mkdir()
            (root/'link').symlink_to(Path(d)/'outside')
            sandbox = Mock()
            sandbox.verify.return_value = {'passed': True}
            worker = AtomWorker({'endpoint':'http://127.0.0.1', 'model':'fake', 'worker':'pi' if os.getenv('GFLO_TEST_PI') else 'scoped'}, sandbox)
            guide = Path(d)/'SKILL.md'
            guide.write_text('Inspect result before submission.')
            worker.config['skill_file'] = str(guide)
            calls = [('read', {'path':'secret'}), ('write', {'path':'link','text':'bad'}),
                     ('write', {'path':'a','text':'ok'}), ('check', {})]
            def reply(i, name, args):
                call = {'id':str(i),'type':'function','function':{'name':name,'arguments':json.dumps(args)}}
                return {'choices':[{'message':{'role':'assistant','tool_calls':[call]}}]}
            worker.request = Mock(side_effect=[reply(i,*c) for i,c in enumerate(calls)] +
                                  [{'choices':[{'message':{'role':'assistant','content':'done'}}]}])
            task = dict(atom=dict(files=['a','link'], test_path='test'), objective='make a', checks=[], max_turns=5)
            task['handoff'] = dict(position=2, total=3, consumers=['ui'])
            result = worker(root,task,None,1)
            prompt = worker.request.call_args.args[1]['messages']
            self.assertIn('Your step:',prompt[1]['content'])
            self.assertIn('consumers',prompt[1]['content'])
            self.assertIn('No shell',prompt[0]['content'])
            self.assertEqual(result['summary'],'done')
            self.assertFalse((Path(d)/'outside').exists())
            self.assertEqual((root/'a').read_text(),'ok')
            sandbox.verify.assert_called_once()
            sandbox.execute.assert_not_called()
            trace = (Path(d)/'attempts/1/trajectory.jsonl').read_text()
            self.assertIn('outside atom scope',trace)
            self.assertIn('Inspect result before submission.',trace)
            if os.getenv('GFLO_TEST_PI'):
                event, = [e for e in map(json.loads, trace.splitlines()) if e['event']=='container']
                self.assertTrue(event['image'].startswith('sha256:'))
                self.assertEqual(subprocess.check_output(
                    ['docker','ps','-aq','--filter','name='+event['name']]), b'')

    def test_only_accepted_dependencies_in_scope(self):
        from gflo.queue import inputs
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'api').write_text('v2')
            steps = [dict(id=k, atom=dict(files=[k])) for k in ('api','secret','next')]
            steps[-1]['atom']['read'] = ['api']
            done = {k:dict(status='accepted',commit=k+'2') for k in ('api','secret')}
            subprocess.run(['git', 'init', '-q', d], check=True)
            subprocess.run(['git', '-C', d, 'add', 'api'], check=True)
            subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'api'], check=True)
            done['api']['commit'] = 'HEAD'
            result = inputs(root,steps,done,steps[-1])
            self.assertEqual([x['commit'] for x in result],['HEAD'])
            (root/'api').write_text('v3')
            with self.assertRaises(ValueError):
                inputs(root,steps,done,steps[-1])
            subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qam', 'update'], check=True)
            done['api']['commit'] = 'HEAD^'
            done['update'] = dict(status='accepted', commit='HEAD')
            updated = [steps[0], dict(id='update', atom=dict(files=['api'])), steps[-1]]
            self.assertEqual(inputs(root,updated,done,steps[-1])[0]['producer'], 'update')
            done['api']['commit'] = None
            self.assertEqual(inputs(root,steps,done,steps[-1]),[])

    def test_delivery_needs_every_commit(self):
        from ops.factory.replay import delivery
        done = {'a':dict(status='accepted',commit='x',attempts=2),'b':dict(status='accepted')}
        self.assertNotEqual(delivery(['a','b'],done)['status'],'accepted')
        done['b'].update(commit='y',attempts=1)
        self.assertEqual(delivery(['a','b'],done),dict(status='accepted',attempts=3,integrated=2))

    def test_select_requires_disjoint_confirmation_and_exact_revision(self):
        from ops.factory.selection import select, profile
        from ops.skilllab import evidence
        with tempfile.TemporaryDirectory() as d:
            skill = Path(d)/'guide'
            skill.mkdir()
            (skill/'SKILL.md').write_text('Check')
            cfg = dict(model='qwen4',worker='pi')
            data = dict(role='coder',skill='guide',revision=evidence.digest([evidence.tree(skill)]),
                        profile=profile(cfg),finding='Quality candidate',tasks=20,repeats=3,
                        cases=[str(i) for i in range(20)],passed=dict(low90=.01),tokens_per_success=[100,90])
            for name in ('search','confirm'):
                (Path(d)/name).write_text(json.dumps(dict(data,split=name)))
            cfg['skill_evidence'] = [dict(skill=str(skill), search=d+'/search',confirm=d+'/confirm')]
            self.assertIsNone(select(cfg))
            data['cases'] = ['h'+str(i) for i in range(20)]
            (Path(d)/'confirm').write_text(json.dumps(dict(data,split='confirm')))
            self.assertEqual(select(cfg),str(skill))
            (skill/'SKILL.md').write_text('Changed')
            self.assertIsNone(select(cfg))

    def test_only_distinct_search_failures_generate(self):
        from ops.skilllab.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/'factory/run'
            folder.mkdir(parents=True)
            report = dict(split='search',finding='Pilot only',signals={'unmet':['a','a']})
            path = folder/'factory-report.json'
            path.write_text(json.dumps(report))
            self.assertFalse(discover(Path(d)))
            report['signals']['unmet'].append('b')
            path.write_text(json.dumps(report))
            self.assertEqual(discover(Path(d))[0]['name'],'check-deliverables')
            report['split']='confirm'
            path.write_text(json.dumps(report))
            self.assertFalse(discover(Path(d)))

    def test_trace_exposes_only_execution_metadata(self):
        from ops.skilllab.workbench import factory_runs
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/'factory/run'
            folder.mkdir(parents=True)
            (folder/'pair.json').write_text(json.dumps(dict(skill='demo', revision='rev', harness='pi')))
            arm = folder/'pair-0-none'
            arm.mkdir()
            (arm/'results.jsonl').write_text(json.dumps(dict(key='private',status='accepted',attempts=2,integrated=2)))
            report = next(factory_runs(Path(d), lambda p, default:json.loads(p.read_text()) if p.exists() else default))
            self.assertEqual(report['trials'][0]['integrated'],2)
            self.assertNotIn('private',json.dumps(report))

    def test_worker_study_separate_from_skills(self):
        from ops.skilllab.workbench import worker_runs, factory_runs
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/'factory/run'
            folder.mkdir(parents=True)
            data = dict(protocol='abc', harness='pi', skill=None, completed=2, target=6, accepted=2,
                        first_pass=1, tokens_per_success=100, private='secret')
            (folder/'factory-report.json').write_text(json.dumps(data))
            def read(path, default):
                return json.loads(path.read_text()) if path.exists() else default
            self.assertFalse(list(factory_runs(Path(d),read)))
            row = next(worker_runs(Path(d),read))
            self.assertEqual(row['completed'],2)
            self.assertNotIn('private',row)

@unittest.skipUnless(os.getenv('GFLO_TEST_PUBLIC_DOCS'), 'needs Pi image and research zone')
class DocsBridge(unittest.TestCase):
    def test_real_public_reference_through_pi(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'workspace'
            root.mkdir()
            worker = AtomWorker(dict(endpoint='http://127.0.0.1', model='fake', worker='pi',
                                     public_docs=True), Mock())
            call = dict(id='one', type='function', function=dict(name='docs', arguments=json.dumps(
                dict(reference='python.datetime', find='timedelta'))))
            worker.request = Mock(side_effect=[
                dict(choices=[dict(message=dict(role='assistant', tool_calls=[call]))]),
                dict(choices=[dict(message=dict(role='assistant', content='done'))])])
            task = dict(atom=dict(files=['a'], test_path='test'), objective='Check duration support',
                        checks=[], max_turns=3)
            worker(root,task,None,1)
            body = worker.request.call_args.args[1]
            self.assertIn('docs', [t['function']['name'] for t in body['tools']])
            result = json.loads(next(m['content'] for m in body['messages'] if m['role']=='tool'))
            self.assertIn('timedelta', result['untrusted_text'].lower())
