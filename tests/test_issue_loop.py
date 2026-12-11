"""The issue loop (ops/controller/issues.sh) and the lab view it hands the factory (ops/controller/infra_snapshot.sh),
run end to end against a fake Forgejo, ntfy and Prometheus (a stub curl) and a fake rig (a stub ssh). Decision 005
"Owner experience": plain milestone comments, a phone ping only when done or when the owner is needed, one template."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOOP = ROOT / 'ops' / 'controller' / 'issues.sh'
VIEW = ROOT / 'ops' / 'controller' / 'infra_snapshot.sh'

# curl: GET answers come from $FAKE/routes.json (longest matching URL fragment wins), every call is logged to
# $FAKE/calls.jsonl, a POST to .../comments is also stored so the next GET of that thread sees it.
CURL = r'''import json, os, sys
fake = os.environ['FAKE']
args = sys.argv[1:]
url = next(a for a in args if a.startswith('http'))
method = args[args.index('-X') + 1] if '-X' in args else 'GET'
data = args[args.index('-d') + 1] if '-d' in args else None
if '--data-binary' in args:
    data = args[args.index('--data-binary') + 1]
headers = [args[i + 1] for i, a in enumerate(args) if a == '-H']
query = [args[i + 1] for i, a in enumerate(args) if a == '--data-urlencode']
with open(os.path.join(fake, 'calls.jsonl'), 'a') as log:
    log.write(json.dumps({'method': method, 'url': url, 'data': data, 'headers': headers, 'query': query}) + '\n')
routes = json.load(open(os.path.join(fake, 'routes.json')))
if method == 'POST' and url.endswith('/comments'):
    key = url.split('/api/v1/')[1]
    if os.path.exists(os.path.join(fake, 'failpost')) and f"/issues/{key.split('/')[-2]}/" in open(os.path.join(fake, 'failpost')).read():
        sys.exit(22)  # this issue's comments cannot be posted
    routes.setdefault(key, []).append({'user': {'login': 'factory'}, 'body': json.loads(data)['body']})
    json.dump(routes, open(os.path.join(fake, 'routes.json'), 'w'))
if method != 'GET':
    print('{}'); sys.exit(0)
if '/api/v1/query' in url:
    key = 'prom:' + query[0].split('=', 1)[1]
    if key not in routes:
        sys.exit(22)
    print(json.dumps({'data': {'result': routes[key]}})); sys.exit(0)
if '/comments?' in url:  # a thread, paged as Forgejo pages it (at most 50 per page)
    params = dict(p.split('=', 1) for p in url.split('?', 1)[1].split('&'))
    limit, page = min(int(params.get('limit', 50)), 50), int(params.get('page', 1))
    print(json.dumps(routes.get(url.split('/api/v1/')[1].split('?')[0], [])[(page - 1) * limit:page * limit])); sys.exit(0)
match = max((k for k in routes if k in url), key=len, default=None)
if match is None:
    sys.exit(22)
print(json.dumps(routes[match]))
'''

# ssh: the rig. `gpu-lease` is installed when $FAKE/leased exists; `gpu-lease status` prints $FAKE/holder; the rig
# metrics show $FAKE/unleased (a GPU job without a lease); the answer run prints $FAKE/answer (rc line + result JSON).
# Snapshots and tar uploads are swallowed; everything else succeeds silently. Each command line goes to $FAKE/rig.log.
SSH = r'''#!/bin/sh
for last; do :; done
echo "$last" >> "$FAKE/rig.log"
case "$last" in
  *"test -x"*) [ -f "$FAKE/leased" ] && echo 1 ;;
  *"gpu-lease status"*) cat "$FAKE/holder" 2>/dev/null || echo '{"holder": null}' ;;
  *gflo.prom*) cat "$FAKE/unleased" 2>/dev/null ;;
  *answer.py*) cat "$FAKE/answer" ;;
  *) case " $* " in *" -n "*) ;; *) cat > /dev/null ;; esac ;;
esac
exit 0
'''


def labels(*names):
    return [{'name': n} for n in names]


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq') and shutil.which('flock'), 'bash, jq and flock needed')
class IssueLoop(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.bin = self.fake / 'bin'
        self.bin.mkdir()
        (self.bin / 'curl').write_text(f'#!{sys.executable}\n' + CURL)
        (self.bin / 'ssh').write_text(SSH)
        for stub in ('curl', 'ssh'):
            (self.bin / stub).chmod(0o755)
        (self.fake / 'token').write_text('forgejo-secret')
        (self.fake / 'ntfy').write_text('ntfy-secret')
        (self.fake / 'answer').write_text('0\n' + json.dumps({'answer': 'node-1 has 32 GB.', 'calls': 3, 'forced': False,
                                                             'mode': 'lab', 'seconds': 40}) + '\n')
        self.routes = {
            'repos/search': {'data': [{'full_name': 'o/lab'}]},
            'repos/o/lab/labels?limit=50': [{'name': n, 'id': i} for i, n in
                                            enumerate(['factory', 'question', 'change', 'app', 'working', 'stuck'], 1)],
            'repos/o/lab/archive': '',
        }

    def issue(self, n, title, body, names, thread=()):
        self.routes.setdefault('repos/o/lab/issues?state=open&type=issues&labels=factory&limit=50', []).append(
            {'number': n, 'title': title, 'body': body, 'labels': labels(*names)})
        self.routes[f'repos/o/lab/issues/{n}/comments'] = list(thread)

    def run_loop(self):
        (self.fake / 'routes.json').write_text(json.dumps(self.routes))
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake),
                   FORGEJO_API='https://git.example/api/v1', FORGEJO_TOKEN_FILE=str(self.fake / 'token'),
                   GFLO_NTFY_TOKEN_FILE=str(self.fake / 'ntfy'), GFLO_NTFY_URLS='https://ntfy.example',
                   PROMETHEUS_URL='http://prom.example', XDG_RUNTIME_DIR=str(self.fake))
        done = subprocess.run(['bash', str(LOOP)], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.routes = json.loads((self.fake / 'routes.json').read_text())
        calls = [json.loads(line) for line in (self.fake / 'calls.jsonl').read_text().splitlines()]
        (self.fake / 'calls.jsonl').unlink()
        return calls

    def posted(self, calls, n):
        return [json.loads(c['data'])['body'] for c in calls
                if c['method'] == 'POST' and c['url'].endswith(f'/issues/{n}/comments')]

    def pings(self, calls):
        return [(next(h for h in c['headers'] if h.startswith('Priority:')), next(h for h in c['headers'] if h.startswith('Title:')))
                for c in calls if c['url'].startswith('https://ntfy.example')]

    def label_posts(self, calls, n):
        return [json.loads(c['data'])['labels'] for c in calls
                if c['method'] == 'POST' and c['url'].endswith(f'/issues/{n}/labels')]

    def rig_log(self):
        return (self.fake / 'rig.log').read_text() if (self.fake / 'rig.log').exists() else ''

    def test_a_template_question_is_acknowledged_answered_and_pinged_once_as_done(self):
        self.issue(5, 'How much RAM?', '### What do you need?\n\nAn answer to a question\n\n### Your request\n\nOn node-1.', ['factory'])
        calls = self.run_loop()
        bodies = self.posted(calls, 5)
        self.assertEqual([b.split('\n')[0] for b in bodies], ['<!-- gflo:ack -->', '<!-- gflo:reply -->'])
        self.assertIn('node-1 has 32 GB.', bodies[1])
        self.assertIn([2], self.label_posts(calls, 5))  # the dropdown answer became the `question` label
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Answered: How much RAM?')])
        self.assertIn('--snapshot lab=', self.rig_log())
        # the model runs at its registry reasoning level (qwen4-35b refuses the base "medium"; home-lab#3, 2026-12-10)
        self.assertIn("/ops/models/registry.json '.model = $m | .reasoning = ($r[0].models[$m].reasoning // .reasoning)'", self.rig_log())
        # the next round sees the reply after the owner's message: nothing more is said or sent
        again = self.run_loop()
        self.assertEqual((self.posted(again, 5), self.pings(again)), ([], []))

    def test_the_live_lab_view_reaches_the_answer_run(self):
        self.issue(5, 'Is grafana up?', 'Is it?', ['factory', 'question'])
        self.routes['prom:probe_success{job="services"}'] = [
            {'metric': {'instance': 'node-1', 'service': 'grafana'}, 'value': [0, '0']}]
        self.run_loop()
        self.assertIn('--snapshot lab-now=', self.rig_log())

    def test_a_change_request_gets_one_plain_note_and_no_run_and_no_ping(self):
        self.issue(7, 'Add a dashboard', '### What do you need?\n\nSomething changed or built\n\n### Your request\n\nA page.', ['factory'])
        calls = self.run_loop()
        bodies = self.posted(calls, 7)
        self.assertEqual(len(bodies), 1)
        self.assertTrue(bodies[0].startswith('<!-- gflo:later -->'))
        self.assertIn([3], self.label_posts(calls, 7))  # `change`
        self.assertEqual(self.pings(calls), [])
        self.assertNotIn('answer.py', self.rig_log())
        self.assertEqual(self.posted(self.run_loop(), 7), [])  # said once, not every two minutes

    def test_an_app_label_counts_as_a_change_request(self):
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        calls = self.run_loop()
        self.assertTrue(self.posted(calls, 1)[0].startswith('<!-- gflo:later -->'))
        self.assertEqual(self.label_posts(calls, 1), [])

    def test_a_failed_run_says_so_plainly_and_pings_that_the_owner_is_needed(self):
        (self.fake / 'answer').write_text('1\n')
        self.issue(9, 'Why?', 'Because.', ['factory', 'question'])
        calls = self.run_loop()
        stuck = self.posted(calls, 9)[-1]
        self.assertTrue(stuck.startswith('<!-- gflo:stuck -->\nI couldn\'t finish this one. Reply here'))
        self.assertIn('<details><summary>Technical details</summary>', stuck)
        self.assertEqual(self.pings(calls), [('Priority: high', 'Title: Needs you: Why?')])

    def test_a_follow_up_after_the_reply_is_answered_again(self):
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'], thread=[
            {'user': {'login': 'factory'}, 'body': '<!-- gflo:reply -->\n32 GB'},
            {'user': {'login': 'owner'}, 'body': 'And node-2?'}])
        calls = self.run_loop()
        self.assertEqual([b.split('\n')[0] for b in self.posted(calls, 5)], ['<!-- gflo:ack -->', '<!-- gflo:reply -->'])

    def test_no_secret_reaches_the_phone_or_the_thread(self):
        (self.fake / 'answer').write_text('1\n')
        self.issue(9, 'Why?', 'Because.', ['factory', 'question'])
        calls = self.run_loop()
        for c in calls:
            if c['method'] == 'POST':
                self.assertNotIn('forgejo-secret', c['data'] or '')
                self.assertNotIn('ntfy-secret', c['data'] or '')

    def kinds(self, calls, n):
        return [b.split('\n')[0].removeprefix('<!-- gflo:').removesuffix(' -->') for b in self.posted(calls, n)]

    def test_behind_a_lease_holder_it_says_queued_once_and_answers_after_the_handover(self):
        (self.fake / 'leased').write_text('')
        (self.fake / 'holder').write_text('{"holder": {"name": "queue:146"}}')
        answer = (self.fake / 'answer').read_text()
        (self.fake / 'answer').write_text('75\n')  # no handover within the wait: give up this round
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'])
        first, second = self.run_loop(), self.run_loop()
        (self.fake / 'holder').write_text('{"holder": null}')
        (self.fake / 'answer').write_text(answer)
        third = self.run_loop()
        self.assertEqual((self.kinds(first, 5), self.kinds(second, 5), self.kinds(third, 5)), (['queued'], [], ['reply']))
        self.assertEqual((self.pings(first), self.pings(second), self.pings(third)),
                         ([], [], [('Priority: default', 'Title: Answered: RAM?')]))
        self.assertIn('--class factory --wait-max', self.rig_log())

    def test_a_failure_while_waiting_for_the_lease_is_reported_once(self):
        (self.fake / 'leased').write_text('')
        (self.fake / 'holder').write_text('{"holder": {"name": "queue:146"}}')
        (self.fake / 'answer').write_text('1\n')
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'])
        first, second = self.run_loop(), self.run_loop()
        self.assertEqual((self.kinds(first, 5), self.kinds(second, 5)), (['queued', 'stuck'], []))
        self.assertEqual((self.pings(first), self.pings(second)), ([('Priority: high', 'Title: Needs you: RAM?')], []))

    def test_an_unleased_gpu_job_makes_it_wait_quietly_then_answer(self):
        (self.fake / 'unleased').write_text('gflo_job{kind="rolebench",name="x"} 1\n')
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'])
        first, second = self.run_loop(), self.run_loop()
        self.assertNotIn('answer.py', self.rig_log())
        self.assertIn('touch ~/rolebench/queue/yield', self.rig_log())
        (self.fake / 'unleased').unlink()
        third = self.run_loop()
        self.assertEqual((self.kinds(first, 5), self.kinds(second, 5), self.kinds(third, 5)), (['queued'], [], ['reply']))

    def test_a_reply_after_a_failure_retries(self):
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question', 'stuck'], thread=[
            {'user': {'login': 'factory'}, 'body': '<!-- gflo:ack -->\nGot it'},
            {'user': {'login': 'factory'}, 'body': '<!-- gflo:stuck -->\nfailed'},
            {'user': {'login': 'owner'}, 'body': 'retry'}])
        self.assertEqual(self.kinds(self.run_loop(), 5), ['ack', 'reply'])

    def test_the_factorys_own_proposals_wait_for_the_owner(self):
        self.issue(6, 'Proposal', 'Should I?', ['factory', 'factory-proposed'])
        calls = self.run_loop()
        self.assertEqual((self.posted(calls, 6), self.label_posts(calls, 6)), ([], []))

    def test_a_post_that_fails_on_one_issue_does_not_stop_the_others(self):
        (self.fake / 'failpost').write_text('/issues/7/')
        self.issue(7, 'Add a page', 'A page.', ['factory', 'change'])
        self.issue(8, 'RAM?', 'How much?', ['factory', 'question'])
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 8), ['ack', 'reply'])
        self.assertIn('rm -f ~/rolebench/queue/yield', self.rig_log())

    def test_a_long_thread_is_read_to_its_end(self):
        # Forgejo returns at most 50 comments per page; the owner's latest message is on the second page
        thread = []
        for i in range(30):
            thread += [{'user': {'login': 'owner'}, 'body': f'q{i}'}, {'user': {'login': 'factory'}, 'body': '<!-- gflo:reply -->\na'}]
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'], thread=thread + [{'user': {'login': 'owner'}, 'body': 'last'}])
        self.assertEqual(self.kinds(self.run_loop(), 5), ['ack', 'reply'])
        self.assertEqual(self.kinds(self.run_loop(), 5), [])  # the reply on page 2 is seen: not answered again
        self.issue(9, 'Done?', 'Done.', ['factory', 'question'], thread=thread)  # the reply is the 60th comment
        self.assertEqual(self.kinds(self.run_loop(), 9), [])

    def test_only_the_dropdown_answer_decides_the_kind(self):
        body = ('### What do you need?\n\nAn answer to a question\n\n### Your request\n\n'
                'Would "Something changed or built" be the right choice for a new page?')
        self.issue(5, 'Which choice?', body, ['factory'])
        calls = self.run_loop()
        self.assertIn([2], self.label_posts(calls, 5))  # question
        self.assertEqual(self.kinds(calls, 5), ['ack', 'reply'])


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq'), 'bash and jq needed')
class LabView(unittest.TestCase):
    """infra_snapshot.sh: a fixed set of read-only queries rendered as Markdown; no input selects a query."""

    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.bin = self.fake / 'bin'
        self.bin.mkdir()
        (self.bin / 'curl').write_text(f'#!{sys.executable}\n' + CURL)
        (self.bin / 'curl').chmod(0o755)
        (self.fake / 'token').write_text('forgejo-secret')

    def view(self, routes):
        (self.fake / 'routes.json').write_text(json.dumps(routes))
        out = self.fake / 'view'
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake),
                   FORGEJO_API='https://git.example/api/v1', FORGEJO_TOKEN_FILE=str(self.fake / 'token'),
                   PROMETHEUS_URL='http://prom.example')
        done = subprocess.run(['bash', str(VIEW), str(out)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = [json.loads(line) for line in (self.fake / 'calls.jsonl').read_text().splitlines()]
        return {p.name: p.read_text() for p in out.iterdir()}, calls

    def test_down_services_holders_and_open_work_are_shown(self):
        files, _ = self.view({
            'prom:probe_success{job="services"}': [
                {'metric': {'instance': 'node-1', 'service': 'grafana'}, 'value': [0, '0']},
                {'metric': {'instance': 'node-1', 'service': 'git'}, 'value': [0, '1']}],
            'prom:gflo_queue_job_eta_minutes{state="running"}': [{'metric': {'name': '146-features-repeats', 'state': 'running'}, 'value': [0, '231.4']}],
            'prom:gflo_job': [{'metric': {'kind': 'gflo', 'name': 'gflo'}, 'value': [0, '1']}],
            'prom:gflo_gpu_lease': [{'metric': {'name': 'queue:146', 'class': 'batch', 'role': 'holder'}, 'value': [0, '1']},
                                    {'metric': {'name': 'issue:o-lab-5', 'class': 'factory', 'role': 'waiting'}, 'value': [0, '1']}],
            'repos/search': {'data': [{'full_name': 'o/lab'}]},
            'repos/o/lab/issues?state=open': [{'number': 4, 'title': 'Disk?', 'labels': labels('factory')}],
            'repos/o/lab/pulls?state=open': [],
            'repos/o/lab/commits/main/status': {'state': 'success', 'statuses': [{'context': 'trusted/paths', 'status': 'success'}]},
        })
        self.assertIn('- node-1 · grafana · **DOWN**', files['services.md'])
        self.assertIn('- node-1 · git · up', files['services.md'])
        self.assertIn('queue:146 · class batch · holds the GPU', files['factory.md'])
        self.assertIn('issue:o-lab-5 · class factory · waiting, place 1', files['factory.md'])
        self.assertIn('- running job: 146-features-repeats, about 231 minutes left', files['factory.md'])
        self.assertIn('- GPU process type: gflo\n', files['factory.md'])
        self.assertIn('- #4 Disk? [factory]', files['forgejo.md'])
        self.assertIn('Checks on main: success (trusted/paths: success)', files['forgejo.md'])
        self.assertEqual(files['alerts.md'].splitlines()[-1], 'None.')

    def test_prometheus_down_still_gives_a_view_and_no_secret_is_written(self):
        files, calls = self.view({'repos/search': {'data': []}})
        self.assertIn('Nobody holds the GPU.', files['factory.md'])
        self.assertFalse(any('forgejo-secret' in text for text in files.values()))

    def test_only_reads(self):
        _, calls = self.view({'repos/search': {'data': [{'full_name': 'o/lab'}]}})
        self.assertEqual({c['method'] for c in calls}, {'GET'})
        self.assertTrue(all(c['url'].startswith(('http://prom.example/api/v1/query', 'https://git.example/api/v1/'))
                            for c in calls))


if __name__ == '__main__':
    unittest.main()
