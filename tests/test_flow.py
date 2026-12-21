"""The factory flow view (ops/factory/flow.py): what each request went through, read from the rig's files."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def load(home):
    for key, sub in (('FACTORY', 'factory'), ('APPS', 'apps'), ('QUEUE', 'queue'), ('LEASE', 'lease'), ('PROM', 'gflo.prom')):
        os.environ['GFLO_FLOW_' + key] = str(home / sub)
    spec = importlib.util.spec_from_file_location('flow', ROOT / 'ops' / 'factory' / 'flow.py')
    flow = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(flow)
    return flow


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


class Flow(unittest.TestCase):
    def test_chat_create_routes_only_with_known_labels(self):
        from unittest.mock import Mock
        write(self.flow.FACTORY/'loop/repos.txt','o/app\n')
        create = dict(repo='o/app',action='create',title='Title',body='Message',kind='change')
        labels = [dict(name='factory',id=7),dict(name='change',id=9)]
        call = Mock(side_effect=[labels,dict(number=5,labels=labels)])
        self.assertEqual(self.flow.conversation(create,'user',call),dict(number=5,routed=True))
        self.assertEqual(call.call_args.args[:2],('user','o/app/issues'))
        self.assertEqual(call.call_args.args[2]['labels'],[7,9])
        self.assertRegex(call.call_args.args[2]['body'],r'^Message\n\n<!-- factory-receipt:[a-f0-9]{32} -->$')
        for changes in [dict(repo='other/app'),dict(repo='../app'),dict(kind='admin'),dict(body='<!-- gflo:reply -->')]:
            with self.assertRaises(ValueError):
                self.flow.conversation(dict(create,**changes),'user',call)
        self.assertEqual(call.call_count,2)
        with self.assertRaises(ValueError):
            self.flow.conversation(create,'user',lambda *a:[])

    def test_chat_reads_only_message_fields_and_checks_thread_before_post(self):
        from unittest.mock import Mock
        write(self.flow.FACTORY/'loop/repos.txt','o/app\n')
        post = dict(user=dict(login='user',email='PRIVATE'),created_at='now',body='hello')
        issue = dict(post,state='open',title='t',updated_at='v1',labels=[dict(name='factory')])
        query = dict(repo='o/app',action='read',number=1)
        result = self.flow.conversation(query,'token',Mock(side_effect=[issue,[post]]))
        self.assertEqual(len(result['messages']),2)
        self.assertNotIn('PRIVATE',str(result))
        reply = dict(query,action='reply',body='ok',updated='v1')
        for change in [dict(state='closed'),dict(labels=[]),dict(updated_at='v2'),dict(pull_request={'id':1}),
                       dict(labels=issue['labels']+[dict(name='factory-proposed')])]:
            call = Mock(return_value=dict(issue,**change))
            with self.assertRaises(ValueError):
                self.flow.conversation(reply,'token',call)
            call.assert_called_once()
        call = Mock(side_effect=[issue,{}])
        self.flow.conversation(reply,'token',call)
        self.assertEqual(call.call_args.args[:2],('token','o/app/issues/1/comments'))
        self.assertTrue(call.call_args.args[2]['body'].startswith('ok\n\n<!-- factory-receipt:'))
    def test_submission_id_survives_rotation_and_refuses_changed_payload(self):
        from unittest.mock import patch
        write(self.flow.FACTORY/'loop/repos.txt','o/app\n')
        create = dict(repo='o/app',action='create',title='Title',body='Message',kind='change',operation='a'*32)
        labels = [dict(name='factory',id=7),dict(name='change',id=9)]
        writes = []
        def call(token,path,payload=None):
            if payload:
                writes.append(payload)
                return dict(number=4,labels=labels)
            return labels
        self.flow.conversation(create,'old',call)
        with patch.object(self.flow.time,'time',return_value=time.time()+1800):
            self.assertTrue(self.flow.conversation(create,'new',call)['recovered'])
            with self.assertRaises(ValueError):
                self.flow.conversation(dict(create,body='Different'),'new',call)
        self.assertEqual(len(writes),1)

    def test_outcomes_group_retries_and_expose_missing_cost(self):
        now=int(time.time())
        for offset in range(3):
            run=self.flow.FACTORY/'changes/o-app-8'/str(now+offset)
            write(run/'engine/record.json',dict(request='private',base='a' if offset<2 else 'b'))
            write(run/'status.json',dict(phase='failed') if not offset else
                  dict(phase='done',outcome='delivered',pr='link',verification_version=2))
        summary=self.flow.outcomes([r for r in self.flow.requests(now) if r['issue']=='o/app#8'])
        self.assertEqual((summary['runs'],summary['intents'],summary['first_verified'],summary['verified']),(3,2,1,2))
        self.assertEqual(summary['missing_cost'],3)
        self.assertNotIn('private',str(summary))

    def test_active_budget_is_not_hidden_behind_twelve_newer_records(self):
        import os
        engine=self.flow.FACTORY/'live/engine'
        old=write(engine/'record.json',dict(loop='atoms',status='building'))
        os.utime(old,(1,1))
        write(engine/'request-budget.json',dict(calls=[dict(role='qa',status='incomplete')]))
        for i in range(12):
            write(self.flow.FACTORY/f'trial-{i}/engine/record.json',dict(loop='atoms',status='verified'))
        self.assertTrue(any(p['name']=='live' and p['active'] for p in self.flow.projects()))

    def test_trial_and_issue_share_lifecycle_outside_history_window(self):
        now=time.time()
        import os
        write(self.flow.LEASE/'state.json',dict(holder=dict(name='skills'),waiting=[
            dict(id='w',phase_since=time.monotonic()-500)]))
        issue=self.flow.FACTORY/'changes/o-app-8'/str(int(now)-1500)
        for folder in (issue,self.flow.FACTORY/'old'):
            path=write(folder/'engine/record.json',dict(loop='atoms',gpu_lease='w'))
            os.utime(path,(1,1))
        for i in range(14):
            write(self.flow.FACTORY/f'trial-{i}/engine/record.json',dict(loop='atoms',status='verified'))
        trial=next(p for p in self.flow.projects() if p['name']=='old')
        run=self.flow.run_view(issue,now)
        for row in (run,trial):
            self.assertEqual(row['lifecycle'],'waiting_gpu')
            self.assertTrue(row['active'])
            self.assertFalse(row['stale'])
        write(issue/'status.json',dict(phase='done',outcome='delivered',pr='url'))
        self.assertEqual(self.flow.run_view(issue,now)['lifecycle'],'awaiting_review')
        write(issue/'deploy/status.json',dict(phase='failed'))
        self.assertEqual(self.flow.run_view(issue,now)['lifecycle'],'deploy_failed')

    def test_create_timeout_restart_and_delayed_visibility(self):
        write(self.flow.FACTORY/'loop/repos.txt','o/app\n')
        create = dict(repo='o/app',action='create',title='Title',body='Private message',kind='change')
        labels = [dict(name='factory',id=7),dict(name='change',id=9)]
        writes = []
        visible = False
        with self.assertRaises(self.flow.Unconfirmed):
            self.flow.conversation(dict(create,action='check_create'),'private-token',lambda *args: labels)
        def call(token,path,payload=None):
            if '/labels?' in path:
                return labels
            if payload:
                writes.append(payload)
                raise TimeoutError
            self.assertIn('state=all',path)
            return [dict(writes[0],number=7,labels=labels)] if visible else []
        with self.assertRaises(self.flow.Unconfirmed):
            self.flow.conversation(create,'private-token',call)
        self.flow = load(self.flow.FACTORY.parent)
        visible = True
        for _ in range(2):
            self.assertEqual(self.flow.conversation(create,'private-token',call),dict(number=7,routed=True,recovered=True))
        self.assertEqual(len(writes),1)
        raw = (self.flow.FACTORY/'.submissions/receipts.sqlite').read_bytes()
        for value in (b'private-token', b'Private message'):
            self.assertNotIn(value,raw)

    def test_reply_race_and_changed_version(self):
        from concurrent.futures import ThreadPoolExecutor
        write(self.flow.FACTORY/'loop/repos.txt','o/app\n')
        reply = dict(repo='o/app',action='reply',body='ok',number=1,updated='v1')
        issue = dict(state='open',updated_at='v1',labels=[dict(name='factory')],body='hello',
                     user=dict(login='author'),created_at='now',title='title')
        writes = []
        entered, release = threading.Event(), threading.Event()
        def call(token,path,payload=None):
            if payload:
                writes.append(payload)
                entered.set()
                if not release.wait(5):
                    raise AssertionError('concurrent retry stalled')
                issue['updated_at']='v2'
                raise TimeoutError
            if '/comments' in path:
                return [dict(issue,body=writes[0]['body'])] if release.is_set() else []
            return dict(issue)
        with ThreadPoolExecutor() as pool:
            first = pool.submit(self.flow.conversation,reply,'user',call)
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(self.flow.Unconfirmed):
                    self.flow.conversation(reply,'user',call)
            finally:
                release.set()
            self.assertTrue(first.result()['recovered'])
        for version in ('v1','v2'):
            self.assertTrue(self.flow.conversation(dict(reply,updated=version),'user',call)['recovered'])
        self.assertEqual(len(writes),1)
        result = self.flow.conversation(dict(reply,action='read'),'user',call)
        self.assertEqual(result['messages'][-1]['body'],'ok')



    def test_trial_wait_uses_lease_identity_and_clears_on_release(self):
        write(self.flow.FACTORY/'trial/engine/record.json',dict(loop='atoms',gpu_lease='secret-id'))
        state = self.flow.LEASE/'state.json'
        write(state,dict(holder=dict(name='skills:job'),waiting=[
            dict(id='secret-id',phase_since=time.monotonic()-600)]))
        project, = self.flow.projects()
        self.assertTrue(project['gpu']['waiting'])
        self.assertGreaterEqual(project['gpu']['seconds'],600)
        self.assertEqual(project['gpu']['holder'],'skills:job')
        self.assertNotIn('secret-id',json.dumps(project))
        write(state,dict(holder=dict(id='secret-id')))
        self.assertFalse(self.flow.projects()[0]['gpu']['waiting'])
        write(state,dict(waiting=[dict(name='trial',id='unrelated')]))
        self.assertIsNone(self.flow.projects()[0]['gpu'])

    def test_trial_progress_and_holdout_without_private_text(self):
        root = self.flow.FACTORY/'trial-1'
        write(root/'engine/record.json',dict(loop='atoms',request='PRIVATE',
              progressive=dict(status='trying',commands=3,evidence='PRIVATE')))
        write(root/'engine/request-budget.json',dict(calls=[dict(role='coder',status='incomplete')]))
        project, = self.flow.projects()
        self.assertEqual(project['direct']['commands'],3)
        self.assertEqual(project['role'],'coder')
        write(root/'engine/queue-spec.json',dict(steps=[dict(id='live',objective='PRIVATE')]))
        write(root/'engine/queue/steps/live/task.json',{})
        project, = self.flow.projects()
        self.assertEqual(project['stages'][0]['rounds'][0]['steps'][0]['status'],'running')
        self.assertNotIn('PRIVATE',json.dumps(project))
        write(root/'engine/record.json',dict(loop='atoms',status='delivered'))
        write(root/'independent.json',dict(passed=False,output='PRIVATE'))
        project, = self.flow.projects()
        self.assertEqual(project['status'],'failed_holdout')
        self.assertNotIn('PRIVATE',json.dumps(project))

    def test_abandoned_engine_is_not_live(self):
        root = self.flow.FACTORY/'changes/o-app-7'/str(int(time.time()))
        write(root/'status.json',dict(phase='engine'))
        write(root/'pid','999999999')
        self.assertTrue(any(i['active'] and i['issue']=='o/app#7' for i in self.flow.requests(time.time())))
        issue = next(i for i in self.flow.requests(time.time()+600) if i['issue']=='o/app#7')
        self.assertFalse(issue['active'])
        self.assertTrue(issue['runs'][0]['stale'])

    def test_direct_progress_omits_draft_and_private_details(self):
        info = dict(status='trying', commands=4, checks=1, reason='private', files=['app.py'])
        self.assertEqual(self.flow.direct_view(dict(progressive=info)), dict(status='trying',commands=4,checks=1))
        self.assertIsNone(self.flow.direct_view(dict(progressive=dict(status='private'))))

    def test_pool_summarizes_only_known_hosts_and_kinds(self):
        root = self.home/'factory/cpu-pool'
        write(root/'nodes.json', {'rig':dict(slots=3,kinds=['python','secret']),
                                   'azure-vm':dict(slots=2,kinds=['index'])})
        write(root/'history.jsonl', dict(host='rig',kind='python',at=self.now,ok=True,body='private'))
        result = self.flow.cpu_pool(self.now)
        self.assertEqual(result[0]['counts'], {'python':1})
        self.assertFalse(result[1]['ready'])
        self.assertNotIn('private', str(result))
        self.assertNotIn('secret', str(result))

    def test_cpu_aggregates_stale_missing_and_fallback(self):
        started = int(self.now)-800
        folder = self.home/'factory/cpu-checks'/f'{started}-2'
        sha = 'a'*40
        write(folder/'0', f'{sha} local running 0 0 0')
        write(folder/'1', f'{sha} local passed 123 567 12')
        result = self.flow.cpu_check(self.now)
        first, second = result['workers']
        self.assertEqual(first['status'], 'stale')
        self.assertTrue(second['fallback'])
        self.assertEqual(second['skipped'], 12)
        write(folder/'1', 'private debug text')
        result = self.flow.cpu_check(self.now)
        self.assertEqual(result['workers'][1]['status'], 'missing')
        self.assertNotIn('private', str(result))
        latest = self.home/'factory/cpu-checks'/f'{started+1}-3-5'
        write(latest/'4', f'{sha} local passed 123 567 12')
        workers = self.flow.cpu_check(self.now)['workers']
        self.assertEqual(len(workers), 5)
        self.assertTrue(workers[4]['fallback'])
        latest.rename(latest.with_name(latest.name+'-local'))
        self.assertFalse(self.flow.cpu_check(self.now)['workers'][4]['fallback'])

    def test_legacy_usage_counts_input_and_output_without_adding_cached_tokens_again(self):
        folder=self.home/'issue/42'
        write(folder.parent/'request-budget-1.json',dict(attempts={'issue/42':100},calls=[
            dict(model='codex:test',usage=dict(input_tokens=50,cached_input_tokens=20,output_tokens=8))]))
        row,=self.flow.role_usage(folder)
        self.assertEqual((row['tokens'],row['missing']),(58,0))

    def test_usage_does_not_pool_retries_or_show_errors(self):
        folder = self.home/'issue/42'
        row = dict(model='local', role='planner', attempt='issue/42', usage={'total_tokens':90})
        write(folder.parent/'request-budget-1.json', dict(calls=[
            row, dict(row, attempt='issue/42/explore', role='explorer'),
            dict(row, attempt='issue/43', model='codex:other'),
            dict(row, status='error', error='private', usage=None)]))
        usage = self.flow.role_usage(folder)
        self.assertEqual([r['role'] for r in usage], ['planner','explorer'])
        self.assertEqual((usage[0]['tokens'], usage[0]['missing'], usage[0]['errors']), (90,1,1))
        self.assertNotIn('private', json.dumps(usage))

    def test_pipeline_launch_and_live_shadow(self):
        engine = self.flow.FACTORY/'engine'
        write(engine/'queue-spec.json',dict(overlap=True, steps=[dict(id='first'),dict(id='second')]))
        write(engine/'queue/ahead-one/0/task/task.json',dict(atom=dict(id='second')))
        write(engine/'queue/queue.json',dict(done={'first':dict(status='accepted')},
              overlap={'first':dict(status='used run',started_at=9,verified_at=11.5)}))
        first,second = self.flow.queue_rounds(engine)[0]['steps']
        self.assertEqual(first['launch_lead_s'],2.5)
        self.assertEqual(first['end'],11.5)
        self.assertEqual(second['overlap'],'speculative')

    def test_study_shows_queue_and_review_without_model_content(self):
        root=self.flow.FACTORY/'study'
        write(root/'tick','')
        self.assertEqual(self.flow.study_status(100,dict(waiting=[dict(name='study:local')]))['status'],'queued')
        job=root/'runs'/('a'*64)
        write(job/'started.json',dict(sample='PRIVATE'))
        write(job/'plan.json',dict(idea='PRIVATE'))
        write(job/'events.jsonl',json.dumps(dict(event='awaiting_review',text='PRIVATE')))
        data=self.flow.study_status(100,{})
        self.assertEqual(data['status'],'awaiting review')
        self.assertNotIn('PRIVATE',str(data))
        write(job/'events.jsonl',json.dumps(dict(event='reviewed',text='PRIVATE')))
        data=self.flow.study_status(100,{})
        self.assertEqual(data['status'],'reviewed')
        self.assertNotIn('PRIVATE',str(data))

    def test_portfolio_exposes_matched_counts_without_private_text(self):
        root=self.flow.FACTORY/'control78'
        write(root/'manifest.json',dict(plan=[{},{}],source='PRIVATE'))
        write(root/'summary.json',dict(rows=[dict(error='PRIVATE'),{}],
            pairs=dict(both=0,solo_only=1,factory_only=0,neither=0,incomplete=0)))
        self.assertEqual(self.flow.portfolio_status(),dict(completed=2,planned=2,both=0,
                         solo_only=1,factory_only=0,neither=0,incomplete=0))

    def test_project_probe_exposes_only_fixed_broker_labels(self):
        trace = write(self.flow.FACTORY/'trial/trajectory.jsonl',''.join(json.dumps(dict(
            event='tool',call=dict(name='project_probe',args='PRIVATE'),result=result))+'\n'
            for result in [dict(runtime='node',decision='granted'),dict(runtime='PRIVATE',decision='denied')]))
        tools = self.flow.model_use(trace)['tools']
        self.assertEqual(tools[0]['runtime'],'node')
        self.assertEqual(tools[1]['decision'],'denied')
        self.assertNotIn('PRIVATE', json.dumps(tools))

    def test_project_role_costs_keep_models_and_only_time_complete_pairs(self):
        root = self.flow.FACTORY/'projects/demo'
        write(root/'record.json',dict(status='building'))
        write(root/'request-budget.json',dict(calls=[
            dict(role='planner',model='qwen4-35b',started=1,finished=4,status='done',usage=dict(total_tokens=30)),
            dict(role='planner',model='qwen4-35b',started=4,finished=5.5,status='error'),
            dict(role='planner',model='other',started=6,status='incomplete'),
            dict(role='qa',status='done')]))
        project, = self.flow.projects()
        self.assertEqual(project['roles']['planner'],dict(models=['qwen4-35b','other'],calls=3,
                         tokens=30,seconds=4.5,timed=2,errors=1))
        self.assertEqual(project['roles']['qa']['models'],['unknown'])
        self.assertEqual(project['roles']['qa']['timed'],0)

    def test_project_monitor_locates_live_atom_and_hides_arguments(self):
        root = self.flow.FACTORY/'projects/demo'
        write(root/'record.json',dict(outline=['one','two'],current=0,status='building',
                                      independent={'output':'PRIVATE oracle'}))
        write(root/'request-budget.json',dict(calls=[dict(role='coder',status='incomplete',error='PRIVATE')]))
        stage = root/'stages/0'
        write(stage/'engine/queue-spec.json',dict(steps=[dict(id='live',atom=dict(files=['a']))]))
        write(stage/'engine/queue/steps/live/task.json',{})
        state = stage/'state/abc'
        write(state/'task.json',dict(atom=dict(id='live')))
        write(state/'attempts/1/input.json',{})
        trace = write(state/'attempts/1/trajectory.jsonl',''.join(json.dumps(r)+'\n' for r in [
            dict(event='container'),dict(event='response',body=dict(usage=dict(prompt_tokens=42,completion_tokens=7))),
            dict(event='tool',call=dict(name='python',args='PRIVATE'),result=dict(exit_code=1,output='PRIVATE')),
            dict(event='tool',call=dict(name='PRIVATE')),dict(event='request')]))
        project, = self.flow.projects()
        self.assertNotIn('PRIVATE',json.dumps(project))
        self.assertEqual(project['role'],'coder')
        step = project['stages'][0]['rounds'][0]['steps'][0]
        self.assertEqual((step['status'],step['prompt'],step['generated']),('running',42,7))
        first, = step['traces']
        self.assertTrue(first['container'] and first['pending'] and first['untimed'])
        self.assertEqual(first['tools'],[dict(name='python',failed=True,turn=1),dict(name='other',failed=False,turn=1)])
        self.assertEqual(project['stages'][1]['status'],'waiting')
    def test_repair_and_dependency_edges_do_not_disclose_paths(self):
        root = self.flow.FACTORY/'projects/build'
        write(root/'record.json',dict(outline=['one','two'],current=1,status='building'))
        stages = root/'stages'
        step = dict(id='make',atom=dict(files=['PRIVATE.py']))
        write(stages/'0/engine/queue-spec.json',dict(steps=[step]))
        write(stages/'0/engine/queue/queue.json',dict(done={'make':dict(status='exhausted')}))
        write(stages/'0/engine/queue-r2-spec.json',dict(steps=[dict(step,id='fix')]))
        write(stages/'0/engine/record.json',dict(rounds=[dict(queue='queue-r2',after=dict(atom='make'))]))
        write(stages/'0/engine/queue-r2/queue.json',dict(done={'fix':dict(status='accepted',commit='abc')}))
        write(stages/'1/engine/queue-spec.json',dict(steps=[dict(id='use',atom=dict(read=['PRIVATE.py']))]))
        item, = self.flow.projects()
        self.assertEqual(item['stages'][0]['rounds'][-1]['repair_of'],'make')
        self.assertEqual(item['stages'][1]['rounds'][0]['steps'][0]['incoming'],['0/queue-r2/fix'])
        self.assertNotIn('PRIVATE',str(item))

    def test_measured_tool_and_model_call_times(self):
        path = write(self.home/'trace','\n'.join(map(json.dumps,[
            dict(event='response',body=dict(usage={'prompt_tokens':5}),active_s=3.1),
            dict(event='tool',call=dict(name='symbols'),active_s=.05)])))
        metrics = self.flow.model_use(path)
        self.assertEqual(metrics['tools'][0]['seconds'],.05)
        self.assertEqual(metrics['model_s'],3.1)
        self.assertFalse(metrics['untimed'])

    def test_worker_runtime_from_observed_attempts(self):
        for attempt, extra in [('1', ''), ('2', '{"event":"container"}\n')]:
            write(self.home / 'state/task/attempts' / attempt / 'trajectory.jsonl',
                  '{"event":"start","config":{"worker":"pi","key":"private"}}\n{"event":"scope"}\n' + extra)
        self.assertEqual(self.flow.worker_runtimes(self.home), ['Pi', 'Pi · Docker'])

    def test_managed_app_projection(self):
        path = self.flow.APPS / 'managed/example/state.json'
        write(path, dict(visibility='private', state='active', secret='hidden',
                         url='javascript:bad', history=[dict(action='deploy', token='hidden')]))
        row = self.flow.inventory()[0]['managed']
        self.assertEqual(row['url'], 'https://example.ts.vpn.lmgx.site/')
        self.assertNotIn('hidden', json.dumps(row))
        write(path, dict(visibility='preview', port=23456, expires=1, state='active'))
        self.assertEqual(self.flow.inventory()[0]['managed']['state'], 'expired')

    def test_inventory_separates_experiments_and_omits_service_configuration(self):
        write(self.flow.FACTORY / 'loop/repos.txt', 'gradrix/demo\ngradrix/u29-eval-case\n../bad\n')
        write(self.flow.APPS / 'services.json', {'demo': {'token': 'SECRET'}})
        write(self.flow.APPS / 'services.jsonl', '{"service":"demo","image":"a","env":"SECRET"}\n')
        apps = self.flow.inventory()
        self.assertEqual([a['experiment'] for a in apps], [False, True])
        self.assertEqual(apps[0]['history'][0]['image'], 'a')
        self.assertNotIn('SECRET', json.dumps(apps))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.now = time.time()
        start = int(self.now) - 4000
        self.start = start
        run = self.home / 'factory' / 'changes' / 'o-my-app-3' / str(start)
        write(run / 'title.txt', 'Add <script>alert(1)</script> export')
        write(run / 'status.json', {'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/my-app/pulls/4'})
        write(run / 'code.sha', 'abc1234\n')
        write(run / 'hosted-auth.json', {'tokens': {'access_token': 'SECRET-LOGIN'}})
        write(run / 'config.json', {'api_key_file': '/k', 'note': 'SECRET-CONFIG'})
        events = [('request', 0), ('earlier', 0), ('intent', 60), ('plan', 120), ('dependencies', 120), ('base', 121),
                  ('steps', 3600), ('integration', 3600), ('final', 3700), ('outcome', 3700)]
        write(run / 'engine' / 'events.jsonl', ''.join(json.dumps({'at': start + t, 'stage': s}) + '\n' for s, t in events))
        write(run / 'engine' / 'record.json', {
            'intent': {'objective': 'Export notes as CSV.', 'acceptance': ['a CSV download']},
            'repairs': [{'kind': 'replan', 'queue': 'queue-r1', 'diagnosis': 'the export ignored the date column'}],
            'final': {'decision': 'accept', 'summary': 'All met.', 'criteria': [{'criterion': 'a CSV download', 'met': True}]}})
        write(run / 'engine' / 'queue-spec.json', {'steps': [{'id': 'export', 'objective': 'add export'}, {'id': 'docs', 'objective': 'docs'}]})
        write(run / 'engine' / 'queue' / 'queue.json', {'done': {'export': {'status': 'accepted', 'attempts': 2, 'run': 'r1'}}})
        write(run / 'engine' / 'queue' / 'steps' / 'export' / 'task.json', '{}')
        write(run / 'engine' / 'queue' / 'steps' / 'export' / 'run.log', 'ok')
        attempts = run / 'state' / 'r1' / 'attempts'
        timing = {'timings': {'prompt_n': 3000, 'prompt_ms': 1000, 'predicted_n': 450, 'predicted_ms': 2000}}
        for n, worker in (('1', {'elapsed_s': 100, 'paused_s': 50}), ('2', {'elapsed_s': 20})):
            write(attempts / n / 'input.json', '{}')
            write(attempts / n / 'trajectory.jsonl', json.dumps({'event': 'request', 'body': {}}) + '\n'
                  + json.dumps({'event': 'response', 'body': timing}) + '\n')
            write(attempts / n / 'worker.json', worker)
            write(attempts / n / 'verification.json', '{}')
        base = start + 200
        for n, (began, worked, checked) in (('1', (0, 160, 190)), ('2', (200, 230, 260))):  # seconds after base
            for name, at in (('input.json', began), ('worker.json', worked), ('verification.json', checked)):
                os.utime(attempts / n / name, (base + at, base + at))
        write(run / 'deploy' / 'status.json', {'phase': 'failed', 'error': 'deploy.json cannot override an owner-supplied runtime setting'})
        loop = self.home / 'factory' / 'loop'
        now = time.strftime('%Y-%m-%dT%H:%M:%S+00:00')
        write(loop / 'events.jsonl', json.dumps({'at': now, 'issue': 'o/my-app#3', 'text': 'building o-my-app-3/1'}) + '\n'
              + json.dumps({'at': now, 'issue': 'o/other#9', 'text': 'answered'}) + '\n')
        write(loop / 'round.json', {'at': now, 'rc': 0, 'interventions': {'o/my-app#3': 2}})
        write(self.home / 'lease' / 'state.json', {'holder': {'name': 'change:o-my-app-3', 'cls': 'factory', 'idle': 5.0},
                                                    'waiting': [{'name': 'queue:210', 'cls': 'batch'}]})
        write(self.home / 'apps' / 'services.jsonl', json.dumps({'service': 'notes', 'status': 'live', 'url': 'http://x'}) + '\n')
        write(self.home / 'gflo.prom', 'gflo_router_cpu_fallback 1\n')
        self.flow = load(self.home)

    def test_a_request_shows_its_stages_steps_attempts_and_outcome(self):
        data = self.flow.collect(self.now)
        req = next(r for r in data['requests'] if r['issue'] == 'o/my-app#3')  # OWNER-REPO-N, the repository has a dash
        run = req['runs'][0]
        spans = {s['stage']: round(s['end'] - s['start']) for s in run['stages']}
        self.assertEqual(spans['intent'], 60)  # an event marks a stage as it finished: from the previous one to it
        self.assertEqual(spans['steps'], 3479)
        self.assertNotIn('working', spans)  # the run ended
        export, docs = run['rounds'][0]['steps']
        self.assertEqual((export['status'], export['attempts'], export['gpu_wait_s']), ('accepted', 2, 50))
        # where the time went: the model (server timings: 3 s a turn), tools (worker time beyond it), checks
        self.assertEqual((export['model_s'], export['tool_s'], export['check_s']), (6, 160 - 50 - 3 + 30 - 3, 60))
        self.assertEqual((export['generated'], export['generate_tps']), (900, 225))
        self.assertEqual(run['totals']['generate_tps'], 225)
        self.assertEqual(run['totals']['accepted'], 1)
        self.assertEqual(docs['status'], 'not reached')  # its round ended without it
        self.assertEqual((run['outcome'], run['code'], run['final']['decision']), ('delivered', 'abc1234', 'accept'))
        self.assertIn('date column', run['repairs'][0]['diagnosis'])
        self.assertIn('owner-supplied', run['deploy']['error'])
        self.assertTrue(any(r['issue'] == 'o/other#9' for r in data['requests']))  # a question without a build is listed

    def test_an_atom_loop_run_names_the_master_s_planning_and_the_atoms_not_reached(self):
        run = self.home / 'factory' / 'changes' / 'o-my-app-3' / str(self.start)
        events = [('request', 0), ('base', 1), ('intent', 500), ('plan', 500), ('rounds', 900), ('revision', 1500), ('outcome', 1600)]
        write(run / 'engine' / 'events.jsonl', ''.join(json.dumps({'at': self.start + t, 'stage': s}) + '\n' for s, t in events))
        record = json.loads((run / 'engine' / 'record.json').read_text())
        write(run / 'engine' / 'record.json', dict(record, loop='atoms'))
        write(run / 'engine' / 'queue' / 'queue.json', {'done': {}})  # the round ended before its second step
        run_view = self.flow.collect(self.now)['requests'][0]['runs'][0]
        labels = {s['stage']: s.get('label') for s in run_view['stages']}
        self.assertEqual((labels['intent'], labels['revision'], labels['rounds']),
                         ('master plans', 'master revises', 'atoms (local coder)'))
        self.assertEqual(run_view['rounds'][0]['steps'][1]['status'], 'not reached')
        self.assertIn('master plans', self.flow.render(self.flow.collect(self.now)))

    def test_a_running_build_ends_in_a_working_span(self):
        run = self.home / 'factory' / 'changes' / 'o-my-app-3' / str(self.start)
        write(run / 'status.json', {'phase': 'engine'})
        spans = self.flow.collect(self.now)['requests'][0]['runs'][0]['stages']
        self.assertEqual(spans[-1]['stage'], 'working')
        self.assertAlmostEqual(spans[-1]['end'], self.now, delta=2)

    def test_the_rig_shows_the_lease_the_router_and_services(self):
        infra = self.flow.collect(self.now)['infra']
        self.assertEqual(infra['lease']['holder'], {'name': 'change:o-my-app-3', 'cls': 'factory', 'idle': True})
        self.assertEqual(infra['cpu_fallback'], '1')
        self.assertEqual(infra['services'][0]['name'], 'notes')
        page = self.flow.render(self.flow.collect(self.now))
        self.assertIn('router on CPU', page)
        self.assertIn('queue:210', page)
        self.assertIn('setup + waiting for the GPU', page)
        self.assertIn('225 tok/s', page)  # the model's speed, per step and per run  # the time before the engine's first stage, named for what it is

    def test_the_page_escapes_what_it_shows_and_never_reads_secrets(self):
        data = self.flow.collect(self.now)
        page = self.flow.render(data)
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertIn('&lt;script&gt;', page)
        for secret in ('SECRET-LOGIN', 'SECRET-CONFIG'):
            self.assertNotIn(secret, page)
            self.assertNotIn(secret, json.dumps(data))

    def test_short_turn_between_samples(self):
        now = time.time()
        event = dict(at=now-1, name="job", cls="batch", prior="held", phase="idle", seconds=.32)
        write(self.home / "lease/events.jsonl", event)
        write(self.flow.CALLS, "\n".join(json.dumps(dict(ts=ts,status=s,client="SECRET"))
            for ts,s in [(now-1,200),(now-4000,200),(now-1,500)])+"\n{")
        page = self.flow.scheduler()
        self.assertIn("1 successful gateway calls · 1 completed holds · 320 ms held", page)
        self.assertNotIn("SECRET", page)

    def test_gpu_service_and_handoff(self):
        event = dict(at=self.now, name="skills:x", cls="batch", prior="held", phase="idle", seconds=320)
        write(self.home / "lease/events.jsonl", "\n".join(json.dumps(dict(event, prior=p)) for p in ("held","borrowed","idle")))
        rows = [dict(name="skills:x", cls="batch", phase=p, age=360) for p in ("held","queued")]
        write(self.home / "lease/health.json", dict(rows=rows, at=time.time(), handoff_s=90))
        page = self.flow.scheduler()
        self.assertIn("skills</td><td>10m</td><td>5m", page)
        self.assertIn("Long hold · 6m", page)
        self.assertIn("eligible in about 90s", page)

    def test_gpu_events_escape_names_and_count_only_grants(self):
        event = dict(at=self.now, name="<script>", cls="batch", prior="queued", phase="held", seconds=17)
        write(self.home / "lease/events.jsonl", json.dumps(event) + "\n" + json.dumps(dict(event, phase="released", seconds=41)))
        page = self.flow.scheduler()
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertEqual(page.count("17.0s"), 3)
        self.assertNotIn("41.0s", page)

    def test_the_server_answers_health_page_and_data_and_nothing_else(self):
        from http.server import ThreadingHTTPServer
        server = []
        original = ThreadingHTTPServer.serve_forever

        def capture(self, *args, **kwargs):
            server.append(self)
            return original(self, *args, **kwargs)
        ThreadingHTTPServer.serve_forever = capture
        self.addCleanup(setattr, ThreadingHTTPServer, 'serve_forever', original)
        threading.Thread(target=self.flow.serve, args=('127.0.0.1', 0), daemon=True).start()
        for _ in range(100):
            if server:
                break
            time.sleep(0.05)
        self.addCleanup(server[0].server_close)
        self.addCleanup(server[0].shutdown)
        base = f'http://127.0.0.1:{server[0].server_address[1]}'
        self.assertEqual(urllib.request.urlopen(base + '/health').read(), b'ok\n')
        self.assertIn(b'Factory', urllib.request.urlopen(base + '/control').read())
        self.assertIn(b'clipboard', urllib.request.urlopen(base + '/control.js').read())
        self.assertIn(b'--accent',urllib.request.urlopen(base+'/factory.css').read())
        headers={'Content-Type':'application/json','Host':'factory.ts.vpn.lmgx.site','Origin':self.flow.ORIGIN}
        for origin,expected in [('https://other.invalid',403),(self.flow.ORIGIN,400)]:
            req=urllib.request.Request(base+'/hermes',b'{}',dict(headers,Origin=origin))
            with self.assertRaises(urllib.error.HTTPError) as fail:
                urllib.request.urlopen(req)
            self.assertEqual(fail.exception.code,expected)
        for origin,expected in [('https://other.invalid',403),(self.flow.ORIGIN,401)]:
            req=urllib.request.Request(base+'/conversation',b'{}',dict(headers,Origin=origin))
            with self.assertRaises(urllib.error.HTTPError) as fail:
                urllib.request.urlopen(req)
            self.assertEqual(fail.exception.code,expected)
        from unittest.mock import Mock
        self.flow.conversation=Mock(return_value=dict(number=10))
        req=urllib.request.Request(base+'/conversation',b'{"action":"read"}',dict(headers,Authorization='Bearer '+'a'*40))
        with urllib.request.urlopen(req) as response:
            self.assertEqual(response.headers['Cache-Control'],'no-store')
            self.assertEqual(json.load(response),dict(number=10))
        page = urllib.request.urlopen(base + '/')
        self.assertIn("default-src 'none'", page.headers['Content-Security-Policy'])
        self.assertIn(b'Work now', page.read())
        research = urllib.request.urlopen(base + '/research')
        self.assertIn(b'No published study', research.read())
        self.assertIn(b'Paired attempts', urllib.request.urlopen(base + '/research.js').read())
        self.assertEqual(research.headers['Cache-Control'], 'no-store')
        self.assertIn(b'o/my-app#3', urllib.request.urlopen(base + '/timeline').read())
        self.assertIn("Scheduler sample missing", urllib.request.urlopen(base + "/gpu").read().decode())
        with urllib.request.urlopen(base+"/gpu/events", timeout=3) as stream:
            self.assertEqual(stream.readline(), b"data: refresh\n")
            stream.readline()
            write(self.flow.CALLS, "{}")
            self.assertEqual(stream.readline(), b"data: refresh\n")
        self.assertIn("GPU utilization · unavailable", self.flow.scheduler())
        self.assertEqual(self.flow.scheduler().count('class="big">—'), 3)
        self.assertIn('requests', json.loads(urllib.request.urlopen(base + '/api.json').read()))
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(base + '/../etc/passwd')


if __name__ == '__main__':
    unittest.main()


class ObserverTest(unittest.TestCase):
    def test_scoped_question(self):
        from unittest.mock import Mock, patch
        flow = load(Path('/unused'))
        cache = Mock()
        data = dict(at=time.time(), requests=[dict(active=True, title='secret')],
                    infra=dict(lease=dict(waiting=['secret'])))
        cache.get.return_value = data
        observer = flow.Observer()
        with patch.object(flow.subprocess, 'run') as run:
            for value in (None, '', '  ', 'a'*1501):
                self.assertEqual(observer.ask(value, cache)[0], 400)
            data['at'] -= 100
            self.assertEqual(flow.Observer().ask('status', cache)[0], 503)
            data['at'] = time.time()
            with observer.lock:
                self.assertEqual(observer.ask('busy', cache)[0], 429)
            run.assert_not_called()
            run.return_value = Mock(returncode=0, stdout='Hermes ready. Tools disabled.\nOne')
            code, result = observer.ask('$(untrusted)', cache)
            self.assertEqual((code,result['answer']), (200,'One'))
            self.assertNotIn('secret', run.call_args.kwargs['input'])
            self.assertNotIn('untrusted', str(run.call_args.args))
            self.assertEqual(observer.ask('repeat', cache)[0], 429)
            for rc, expected in [(75,503),(124,504),(1,503),(0,503)]:
                run.return_value = Mock(returncode=rc,stdout='secret')
                status, result = flow.Observer().ask('status', cache)
                self.assertEqual(status, expected)
                self.assertNotIn('secret', str(result))
