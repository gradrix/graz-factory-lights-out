"""The issue loop (ops/controller/issues.sh) and the lab view it hands the factory (ops/controller/infra_snapshot.sh),
run end to end against a fake Forgejo, ntfy and Prometheus (a stub curl) and a fake rig (a stub ssh). Decision 005
"Owner experience": plain milestone comments, a phone ping only when done or when the owner is needed, one template."""
import base64
import json
import time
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
if method == 'POST' and url.endswith('/merge'):
    key = url.split('/api/v1/')[1].removesuffix('/merge')
    routes[key].update(merged=True, state='closed', merge_commit_sha=routes[key].get('merge_commit_sha', 'merged-sha'))
    json.dump(routes, open(os.path.join(fake, 'routes.json'), 'w'))
if method == 'POST' and url.endswith('/comments'):
    key = url.split('/api/v1/')[1]
    if os.path.exists(os.path.join(fake, 'failpost')) and f"/issues/{key.split('/')[-2]}/" in open(os.path.join(fake, 'failpost')).read():
        sys.exit(22)  # this issue's comments cannot be posted
    routes.setdefault(key, []).append({'user': {'login': 'factory'}, 'body': json.loads(data)['body']})
    json.dump(routes, open(os.path.join(fake, 'routes.json'), 'w'))
if method == 'PATCH' and '/issues/' in url and json.loads(data or '{}').get('state') == 'closed':  # gone from the open list
    n = int(url.rsplit('/', 1)[1])
    for key in [k for k in routes if '/issues?state=open' in k]:
        routes[key] = [i for i in routes[key] if i.get('number') != n]
    json.dump(routes, open(os.path.join(fake, 'routes.json'), 'w'))
if method != 'GET':
    print('{}'); sys.exit(0)
if '/api/v1/query' in url:
    key = 'prom:' + query[0].split('=', 1)[1]
    if key not in routes:
        sys.exit(22)
    print(json.dumps({'data': {'result': routes[key]}})); sys.exit(0)
if '/comments' in url and '/issues/' in url and not url.rstrip('/').endswith('/comments/'):  # a thread, as Forgejo
    # serves it: at most 50, oldest first; `page` and `limit` are ignored (2026-12-12: a loop that paged by `page` read
    # the same 50 forever); `since` keeps comments created at or after it
    import urllib.parse
    params = dict(p.split('=', 1) for p in url.split('?', 1)[1].split('&')) if '?' in url else {}
    since = urllib.parse.unquote(params.get('since', ''))
    rows = [dict({'id': i + 1, 'created_at': '2026-01-01T%02d:%02d:%02dZ' % (i // 3600, i // 60 % 60, i % 60)}, **c)
            for i, c in enumerate(routes.get(url.split('/api/v1/')[1].split('?')[0], []))]
    print(json.dumps([c for c in rows if c['created_at'] >= since][:50])); sys.exit(0)
match = max((k for k in routes if k in url), key=len, default=None)
if match is None or routes[match] is None:  # None: not found (a longer key can hide a shorter one)
    sys.exit(22)
print(json.dumps(routes[match]))
'''

# ssh: the rig. `gpu-lease` is installed when $FAKE/leased exists; `gpu-lease status` prints $FAKE/holder; the rig
# metrics show $FAKE/unleased (a GPU job without a lease); the answer run prints $FAKE/answer (rc line + result JSON).
# A change build (unit 23c) reports $FAKE/change: status JSON, alive|dead, record JSON (default: running).
# Snapshots and tar uploads are swallowed; everything else succeeds silently. Each command line goes to $FAKE/rig.log.
SSH = r'''#!/bin/sh
for last; do :; done
echo "$last" >> "$FAKE/rig.log"
case "$last" in
  *"/heal/heal.json ]"*) cat "$FAKE/heal_state" 2>/dev/null || echo none ;;
  *"heal.py classify"*) cat "$FAKE/heal_classify" 2>/dev/null || echo '{"cause": "request", "signature": "stopped"}' ;;
  *"heal.py run"*) echo "$last" >> "$FAKE/heal_started" ;;
  *"/heal/main.bundle") cat > "$FAKE/main.bundle" ;;
  *"/heal/fix.patch") cat "$FAKE/fix.patch" 2>/dev/null ;;
  *"/heal/given-up") echo given-up >> "$FAKE/heal_given_up" ;;
  *"/code.sha 2>"*) cat "$FAKE/code.sha" 2>/dev/null ;;
  *"pgrep -f 'factory/change[s]/"*) echo "$last" >> "$FAKE/stops"; echo "101 102" ;;
  *"pgrep -f"*) [ -f "$FAKE/improving" ] && echo busy ;;
  *"/pid; do kill -0"*) cat "$FAKE/builds" 2>/dev/null || echo 0 ;;
  *".proposals // []"*) cat "$FAKE/proposals" 2>/dev/null ;;
  *explore/explore.json*) cat "$FAKE/explore_state" 2>/dev/null || echo ok ;;
  *"explore.py run"*) echo "$last" >> "$FAKE/explore_started" ;;
  *"explore.py show"*) cat "$FAKE/explore_report" 2>/dev/null || echo "Every criterion met." ;;
  *"/released 2>"*) cat "$FAKE/released$(echo "$last" | sed -E 's|.*cat ([^ ]*)/released.*|\1|' | tr / _)" 2>/dev/null ;;
  *"cat > "*"/released") cat > "$FAKE/released$(echo "$last" | sed -E 's|.*cat > ([^ ]*)/released.*|\1|' | tr / _)" ;;
  *"test -x"*) [ -f "$FAKE/leased" ] && echo 1 ;;
  *"gpu-lease status"*) cat "$FAKE/holder" 2>/dev/null || echo '{"holder": null}' ;;
  *gflo.prom*) cat "$FAKE/unleased" 2>/dev/null ;;
  *answer.py*) cat "$FAKE/answer" ;;
  *"ledger.jsonl && echo ledger"*) [ -f "$FAKE/ledger" ] && echo ledger ;;
  *actions_log*) cat "$FAKE/cilog" 2>/dev/null ;;
  *checks.txt*) cat > "$FAKE/checks.txt" ;;
  *"/resumes 2>"*) cat "$FAKE/resumes" 2>/dev/null ;;
  *"hit your usage limit"*) cat "$FAKE/limit_hit" 2>/dev/null ;;
  *"/limit-at 2>"*) cat "$FAKE/limit-at" 2>/dev/null ;;
  *"/limit-resumes 2>"*) cat "$FAKE/limit-resumes" 2>/dev/null ;;
  *"date +%s > "*"/limit-at") date +%s > "$FAKE/limit-at" ;;
  *"/limit-resumes && rm -f "*) echo "$last" | sed -E 's/^echo ([0-9]+) .*/\1/' > "$FAKE/limit-resumes"; rm -f "$FAKE/limit-at" ;;
  *"hosted: ("*) cat "$FAKE/start-profile.json" 2>/dev/null || echo '{}' ;;
  *"> "*"/resumes") echo "$last" | sed -E 's/^echo ([0-9]+) .*/\1/' > "$FAKE/resumes" ;;
  *factory/loop/repos.tmp*) [ -f "$FAKE/rigdown" ] && exit 255; cat > "$FAKE/catalog" ;;
  *factory/loop/round.json*) [ -f "$FAKE/rigdown" ] && exit 255; cat >> "$FAKE/shipped" ;;
  *nohup*) ;;
  *"request.py earlier"*) cat "$FAKE/earlier" 2>/dev/null || echo "[]" ;;
  *plan.json*) cat > "$FAKE/plan.json" ;;
  *request.txt*) cat > "$FAKE/request.txt" ;;
  *deploy/status.json*) cat "$FAKE/deploy" 2>/dev/null || printf '{}\ndead\n' ;;
  *status.json*) cat "$FAKE/change" 2>/dev/null || printf '{}\nalive\n{}\n' ;;
  *request.log*) [ -f "$FAKE/gone" ] && exit 1; echo "Traceback: boom" ;;
  *) case " $* " in *" -n "*) ;; *) cat > /dev/null ;; esac ;;
esac
exit 0
'''


# route.sh stand-in: logs its arguments to $FAKE/route.log, exits with $FAKE/route_rc (default 0).
ROUTE_FAKE = '#!/bin/sh\necho "$*" >> "$FAKE/route.log"; exit $(cat "$FAKE/route_rc" 2>/dev/null || echo 0)\n'
# master_plan.sh stand-in: logs its arguments and earlier attempts, writes $FAKE/master_answer as the plan (exit 0), or exits 1.
MASTER_FAKE = ('#!/bin/sh\necho "$1 $(cat "$3")" >> "$FAKE/master.log"\n'
               '[ -f "$FAKE/master_answer" ] || { echo "quota exhausted" >&2; exit 1; }\ncp "$FAKE/master_answer" "$4"\n')

# labapply.sh stand-in: logs "ACTION SHA"; check prints $FAKE/la_check (default "leds.yml") and exits $FAKE/la_check_rc;
# apply prints $FAKE/la_apply (default "leds.yml") and exits $FAKE/la_apply_rc (default 0).
LABAPPLY_FAKE = ('#!/bin/sh\necho "$1 $2" >> "$FAKE/labapply.log"\n'
                 'cat "$FAKE/la_$1" 2>/dev/null || echo leds.yml\nexit $(cat "$FAKE/la_$1_rc" 2>/dev/null || echo 0)\n')

def labels(*names):
    return [{'name': n} for n in names]


def passing_checks():
    return {'state': 'success', 'total_count': 2, 'statuses': [
        {'context': 'trusted/paths', 'status': 'success'},
        {'context': 'CI / test (pull_request)', 'status': 'success'}]}


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq') and shutil.which('flock'), 'bash, jq and flock needed')
class IssueLoop(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.bin = self.fake / 'bin'
        self.bin.mkdir()
        (self.bin / 'curl').write_text(f'#!{sys.executable}\n' + CURL)
        (self.bin / 'ssh').write_text(SSH)
        (self.bin / 'route').write_text(ROUTE_FAKE)
        (self.bin / 'master').write_text(MASTER_FAKE)
        (self.bin / 'labapply').write_text(LABAPPLY_FAKE)
        (self.bin / 'hosted-auth').write_text('#!/bin/sh\nprintf "%s %s\\n" "$MIN_TTL" "$*" >> "$FAKE/auth.log"\nexit "$(cat "$FAKE/auth-rc" 2>/dev/null || echo 0)"\n')
        for stub in ('curl', 'ssh', 'route', 'labapply', 'master', 'hosted-auth'):
            (self.bin / stub).chmod(0o755)
        (self.fake / 'token').write_text('forgejo-secret')
        (self.fake / 'ntfy').write_text('ntfy-secret')
        (self.fake / 'answer').write_text('0\n' + json.dumps({'answer': 'node-1 has 32 GB.', 'calls': 3, 'forced': False,
                                                             'mode': 'lab', 'seconds': 40}) + '\n')
        self.routes = {
            'repos/search': {'data': [{'full_name': 'o/lab'}]},
            'repos/o/lab/labels?limit=100': [{'name': n, 'id': i} for i, n in
                                            enumerate(['factory', 'question', 'change', 'app', 'working', 'stuck'], 1)],
            'repos/o/lab/archive': '',
            'repos/o/lab/topics': {'topics': ['gflo-factory']},
        }

    def issue(self, n, title, body, names, thread=()):
        self.routes.setdefault('repos/o/lab/issues?state=open&type=issues&limit=50', []).append(
            {'number': n, 'title': title, 'body': body, 'labels': labels(*names)})
        self.routes[f'repos/o/lab/issues/{n}/comments'] = list(thread)

    def run_loop(self):
        (self.fake / 'routes.json').write_text(json.dumps(self.routes))
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake),
                   FORGEJO_API='https://git.example/api/v1', FORGEJO_TOKEN_FILE=str(self.fake / 'token'),
                   GFLO_NTFY_TOKEN_FILE=str(self.fake / 'ntfy'), GFLO_NTFY_URLS='https://ntfy.example',
                   PROMETHEUS_URL='http://prom.example', XDG_RUNTIME_DIR=str(self.fake), GFLO_IMPROVE_STAMP=str(self.fake / 'improve.stamp'), GFLO_INTERVENTIONS=str(self.fake / 'interventions.json'), GFLO_SWEEP_STAMP=str(self.fake / 'sweep.stamp'), GFLO_SWEEP_EVERY_S='3600' if getattr(self, 'sweep', False) else '0', GFLO_IMPROVE_EVERY_S=getattr(self, 'improve_every', ''), GFLO_ROUTE=str(self.bin / 'route'),
                   GFLO_LABAPPLY=str(self.bin / 'labapply'), GFLO_LABAPPLY_RESULTS=str(self.fake / 'la-results'),
                   GFLO_HOSTED_AUTH=str(self.bin / 'hosted-auth'),
                   GFLO_HEAL_STATE=str(self.fake / 'heal'), GFLO_HEAL_REMOTE=str(self.fake / 'gflo.git'), GFLO_HEAL_MIRROR='', GFLO_HEAL_SOURCE=str(self.fake / 'gflo-seed'), GFLO_PROPOSALS=str(self.fake / 'proposals.jsonl'),
                   GFLO_AUTO_ATTEMPTS=getattr(self, 'auto_attempts', '0'),
                   GFLO_RESUMES=getattr(self, 'resumes', '0'),
                   GFLO_MASTER_ON=getattr(self, 'master', '0'), GFLO_MASTER=str(self.bin / 'master'), GFLO_MASTER_LAUNCH=getattr(self, 'master_launch', ''),
                   GFLO_MASTER_DIR=str(self.fake / 'master'), GFLO_MASTER_WAIT_MIN=getattr(self, 'master_wait', '40'))  # 0: what the owner hears once the budget is spent
        done = subprocess.run(['bash', str(LOOP)], env=env, capture_output=True, text=True, timeout=120)
        self.out = done.stdout
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.routes = json.loads((self.fake / 'routes.json').read_text())
        calls = [json.loads(line) for line in (self.fake / 'calls.jsonl').read_text().splitlines()]
        (self.fake / 'calls.jsonl').unlink()
        return calls

    def posted(self, calls, n):
        return [json.loads(c['data'])['body'] for c in calls
                if c['method'] == 'POST' and c['url'].endswith(f'/issues/{n}/comments')]

    def closes(self, calls, n):  # the issue closed by the loop
        return [json.loads(c['data']) for c in calls if c['method'] == 'PATCH' and c['url'].endswith(f'/repos/o/lab/issues/{n}')]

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

    def test_an_answered_question_closes_after_days_without_follow_up_but_not_before(self):
        import datetime
        at = lambda days: (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat()
        answered = lambda days: [{'user': {'login': 'factory'}, 'body': '<!-- gflo:reply -->\nnode-1 has 32 GB.', 'created_at': at(days)}]
        self.issue(5, 'How much RAM?', 'On node-1.', ['factory', 'question'], answered(4))
        self.issue(6, 'Which disk?', 'On node-1.', ['factory', 'question'], answered(1))  # too recent
        self.issue(7, 'Build it', 'x', ['factory', 'change'], answered(9))  # a change waiting for review stays
        self.issue(8, 'Stuck one', 'x', ['factory', 'question'],
                   [{'user': {'login': 'factory'}, 'body': '<!-- gflo:stuck -->\nfailed', 'created_at': at(9)}])
        calls = self.run_loop()
        self.assertEqual([self.closes(calls, n) for n in (5, 6, 7, 8)], [[{'state': 'closed'}], [], [], []])
        self.assertEqual((self.posted(calls, 5), self.pings(calls)), ([], []))

    def test_the_live_lab_view_reaches_the_answer_run(self):
        self.issue(5, 'Is grafana up?', 'Is it?', ['factory', 'question'])
        self.routes['prom:probe_success{job="services"}'] = [
            {'metric': {'instance': 'node-1', 'service': 'grafana'}, 'value': [0, '0']}]
        self.run_loop()
        self.assertIn('--snapshot lab-now=', self.rig_log())

    def change(self, status, alive='dead', record=None):
        if status.get('pr'):  # what the final check accepted; both test heads carry its files
            import datetime
            status = dict(status, head=status.get('head', 'abc1234'), verification_version=status.get('verification_version', 1))
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for sha in ('abc', 'abc1234'):  # Forgejo gives the commit's own id as its tree id: never compared
                self.routes.setdefault(f'repos/o/lab/git/commits/{sha}', {'commit': {'tree': {'sha': sha}, 'committer': {'date': now}}})
            self.routes.setdefault('repos/o/lab/compare/abc1234...abc', {'total_commits': 1, 'files': []})  # abc: a CI-only commit on it
            self.routes.setdefault('repos/o/lab/compare/abc...abc1234', {'total_commits': 0, 'files': []})
        (self.fake / 'change').write_text(json.dumps(status) + f'\n{alive}\n' + json.dumps(record or {}) + '\n')

    def test_hosted_native_run_stages_disposable_auth_and_frontier_only_does_not_take_gpu(self):
        self.issue(7, 'Build a window', 'Show services', ['factory', 'change'])
        (self.fake / 'leased').touch()
        (self.fake / 'start-profile.json').write_text(json.dumps({'hosted': True, 'mode': 'frontier-only', 'seconds': 5400}))
        self.run_loop()
        self.assertIn('5460 ', (self.fake / 'auth.log').read_text())
        starts = [line for line in self.rig_log().splitlines() if 'request.py run' in line]
        self.assertEqual(len(starts), 1)
        self.assertIn('GFLO_CODEX_AUTH=', starts[0])
        self.assertIn('/hosted-auth.json', starts[0])
        self.assertIn('/.local/share/gflo/codex/0.177.3/bin:', starts[0])
        self.assertNotIn('gpu-lease run', starts[0])

    def test_hosted_credential_preflight_failure_cannot_start_a_model_run(self):
        self.issue(7, 'Build a window', 'Show services', ['factory', 'change'])
        (self.fake / 'start-profile.json').write_text(json.dumps({'hosted': True, 'mode': 'hybrid', 'seconds': 5400}))
        (self.fake / 'auth-rc').write_text('2')
        self.run_loop()
        self.assertTrue((self.fake / 'auth.log').exists())
        self.assertFalse(any('request.py run' in line for line in self.rig_log().splitlines()))

    def test_a_change_request_starts_one_build_under_a_factory_lease_and_says_so_once(self):
        (self.fake / 'leased').touch()
        self.issue(7, 'Add a dashboard', '### What do you need?\n\nSomething changed or built\n\n### Your request\n\nA page.', ['factory'])
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 7), ['building'])
        self.assertRegex(self.posted(calls, 7)[0], r'run `o-lab-7/\d+`')
        self.assertIn([3], self.label_posts(calls, 7))  # `change`
        self.assertEqual(self.pings(calls), [])
        starts = [line for line in self.rig_log().splitlines() if 'request.py run' in line]
        self.assertEqual(len(starts), 1)
        self.assertIn('gpu-lease run --name change:o-lab-7 --class factory -- python3 ops/factory/request.py run --repo o/lab --thread o/lab#7 --issue 7', starts[0])
        self.assertNotIn('answer.py', self.rig_log())
        self.change({'phase': 'engine'}, alive='alive')  # still running: nothing said, nothing started
        self.assertEqual(self.kinds(self.run_loop(), 7), [])
        self.assertEqual(sum('request.py run' in line for line in self.rig_log().splitlines()), 1)

    def test_a_new_build_waits_while_another_runs_on_the_rig(self):
        # one build at a time on the one GPU (owner, 2026-12-13: three at once each took 10-40 h)
        (self.fake / 'leased').touch()
        (self.fake / 'builds').write_text('1\n')
        self.issue(7, 'Add a dashboard', '### What do you need?\n\nSomething changed or built\n\n### Your request\n\nA page.', ['factory'])
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 7), [])
        self.assertNotIn('request.py run', self.rig_log())
        self.assertIn('o/lab#7 waiting: 1 build(s) running', self.out)
        (self.fake / 'builds').write_text('0 12\n')  # none running, but the rig's disk is nearly full
        self.assertEqual(self.kinds(self.run_loop(), 7), [])
        self.assertIn('o/lab#7 waiting: the rig has 12 GB free (a build needs 30)', self.out)
        (self.fake / 'builds').write_text('0 300\n')
        self.assertEqual(self.kinds(self.run_loop(), 7), ['building'])

    def test_a_new_project_gets_its_own_protected_repository_and_is_built_there(self):
        self.routes['api/v1/user'] = {'login': 'o'}
        self.routes['repos/o/lab/labels?limit=100'].append({'name': 'project', 'id': 7})
        self.issue(8, 'Recipe Box!', '### What do you need?\n\nA new app or project (its own repository)\n\n### Your request\n\nRecipes.', ['factory'])
        self.routes['repos/o/recipe-box'] = {'description': 'my own repository'}  # taken, not the factory's: left alone
        self.routes['repos/o/recipe-box-2'] = None
        calls = self.run_loop()
        self.assertIn([7], self.label_posts(calls, 8))  # `project`
        made = [json.loads(c['data']) for c in calls if c['method'] == 'POST' and c['url'].endswith('/user/repos')]
        self.assertEqual([(m['name'], m['private'], '[gflo:o/lab#8]' in m['description']) for m in made], [('recipe-box-2', True, True)])
        setup = {(c['method'], c['url'].split('/api/v1/')[1]) for c in calls}
        for call in [('PUT', 'repos/o/recipe-box-2/topics'), ('PUT', 'repos/o/recipe-box-2/collaborators/factory'),
                     ('POST', 'repos/o/recipe-box-2/contents/.forgejo/ISSUE_TEMPLATE/ask.yaml'),
                     ('POST', 'repos/o/recipe-box-2/branch_protections'), ('POST', 'repos/o/recipe-box-2/labels'),
                     ('POST', 'repos/o/recipe-box-2/contents/.forgejo/workflows/ci.yml')]:
            self.assertIn(call, setup)
        ci = next(json.loads(c['data']) for c in calls if c['url'].endswith('/workflows/ci.yml') and c['method'] == 'POST')
        workflow = base64.b64decode(ci['content']).decode()
        self.assertEqual(ci['branch'], 'main')
        self.assertIn('name: CI', workflow)  # the context the merge requires: "CI / test (pull_request)"
        self.assertIn('  test:\n    runs-on: untrusted', workflow)
        self.assertNotIn('secrets.', workflow)
        self.assertIn('[ $? -eq 5 ]', workflow)  # an empty new repository's main is not red
        protection = next(json.loads(c['data']) for c in calls if c['url'].endswith('/branch_protections'))
        self.assertEqual((protection['push_whitelist_usernames'], protection['required_approvals']), (['o'], 1))
        self.assertFalse(any(c['method'] != 'GET' and '/repos/o/recipe-box/' in c['url'] + '/' for c in calls))
        self.assertIn('created the repository https://git.example/o/recipe-box-2', self.posted(calls, 8)[0])
        self.routes['repos/o/recipe-box-2/topics'] = {'topics': ['gflo-factory', 'gflo-automerge']}
        start = next(l for l in self.rig_log().splitlines() if 'request.py run' in l)
        self.assertIn('--repo o/recipe-box-2 --thread o/lab#8 --issue 8', start)
        self.assertNotIn('forgejo-secret', self.rig_log())  # the owner's token never reaches the rig
        # a retry after a stuck build reuses the repository it made (marker), creating nothing new
        self.routes['repos/o/recipe-box-2'] = {'description': made[0]['description']}
        self.routes['repos/o/lab/issues/8/comments'].append({'user': {'login': 'factory'}, 'body': '<!-- gflo:stuck -->\nfailed'})
        self.routes['repos/o/lab/issues/8/comments'].append({'user': {'login': 'o'}, 'body': 'retry'})
        self.routes['repos/o/lab/issues/8/comments'].append({'user': {'login': 'factory'}, 'body': '<!-- gflo:building -->\nbuilding'})
        self.routes['repos/o/recipe-box-2/contents/.forgejo/workflows/ci.yml'] = None  # made before CI was set up
        calls = self.run_loop()
        self.assertFalse(any(c['url'].endswith('/user/repos') for c in calls))
        # a repository made before CI was part of the setup gets it on the next round, even after its build started
        self.assertIn(('POST', 'repos/o/recipe-box-2/contents/.forgejo/workflows/ci.yml'),
                      {(c['method'], c['url'].split('/api/v1/')[1]) for c in calls})
        self.assertIn('--repo o/recipe-box-2 --thread o/lab#8', [l for l in self.rig_log().splitlines() if 'request.py run' in l][-1])

    def test_labels_are_made_once_and_a_doubled_name_still_labels_with_one_id(self):
        # countdown got 26 of each label (2026-12-14): the project setup posted them every round until its build began,
        # and a doubled name made the label request invalid ([43\n242])
        self.routes['api/v1/user'] = {'login': 'o'}
        self.routes['repos/o/lab/labels?limit=100'] += [{'name': 'project', 'id': 7}, {'name': 'project', 'id': 70}]
        self.issue(8, 'Recipe Box', '### What do you need?\n\nA new app or project (its own repository)\n\n### Your request\n\nRecipes.', ['factory'])
        self.routes['repos/o/recipe-box'] = None
        self.routes['repos/o/recipe-box/labels?limit=100'] = [{'name': l.split(':')[0], 'id': 100 + i} for i, l in enumerate(
            ['factory', 'change', 'question', 'app', 'project', 'working', 'stuck', 'web', 'self-improvement'])]
        calls = self.run_loop()
        self.assertIn([7], self.label_posts(calls, 8))
        self.assertFalse([c for c in calls if c['method'] == 'POST' and c['url'].endswith('/recipe-box/labels')])

    def test_the_building_note_says_who_merges(self):
        self.issue(7, 'Add a dashboard', '### What do you need?\n\nSomething changed or built\n\n### Your request\n\nA page.', ['factory'])
        self.assertIn('for you to approve', self.posted(self.run_loop(), 7)[0])
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.issue(9, 'Add a log', '### What do you need?\n\nSomething changed or built\n\n### Your request\n\nA log.', ['factory'])
        self.assertIn('merges it on its own once its checks pass', self.posted(self.run_loop(), 9)[0])

    def test_a_delivered_build_posts_the_pull_request_and_pings_once(self):
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'},
                    record={'summary': 'The window shows the queue.'})
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 1), ['reply'])
        self.assertIn('Ready for review: https://git.example/o/lab/pulls/9', self.posted(calls, 1)[0])
        self.assertIn('The window shows the queue.', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Ready to review: Control plane')])
        self.assertEqual(self.kinds(self.run_loop(), 1), [])

    def test_with_the_automerge_topic_a_passing_pull_request_is_merged_and_said_done_once(self):
        import datetime
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-factory', 'gflo-automerge']}
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        pull = {'merged': False, 'state': 'open', 'user': {'login': 'factory'}, 'head': {'sha': 'abc'}, 'title': '#1: Control plane', 'created_at': now}
        self.routes['repos/o/lab/pulls/9'] = pull
        self.routes['repos/o/lab/commits/abc/status'] = {'state': 'pending', 'total_count': 1}
        calls = self.run_loop()  # checks still running: nothing merged, nothing said
        self.assertEqual((self.kinds(calls, 1), self.pings(calls)), ([], []))
        self.assertFalse(any(c['url'].endswith('/merge') for c in calls))
        self.routes['repos/o/lab/commits/abc/status'] = passing_checks()
        calls = self.run_loop()
        merge = [json.loads(c['data']) for c in calls if c['method'] == 'POST' and c['url'].endswith('/repos/o/lab/pulls/9/merge')]
        self.assertEqual([(m['Do'], m['force_merge']) for m in merge], [('merge', True)])
        self.assertEqual(self.kinds(calls, 1), ['reply'])
        self.assertIn('Done: built, tested and merged https://git.example/o/lab/pulls/9', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Done: Control plane')])
        self.assertEqual(self.closes(calls, 1), [{'state': 'closed'}])  # done: the issue does not linger open
        self.assertIn('reopen it and reply', self.posted(calls, 1)[0])
        self.routes['repos/o/lab/pulls/9'] = dict(pull, merged=True, state='closed')
        self.assertEqual(self.kinds(self.run_loop(), 1), [])

    def test_a_merged_service_is_deployed_and_said_live_once_or_reported_when_its_deploy_fails(self):
        self.auto_attempts = '1'
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': True, 'merge_commit_sha': 'merged-sha', 'state': 'closed', 'user': {'login': 'factory'}, 'head': {'sha': 'abc'},
                                              'title': 't', 'created_at': old}
        self.routes['repos/o/lab/contents/deploy.json'] = {'name': 'deploy.json'}
        calls = self.run_loop()  # merged, deploy.json: the deploy starts, nothing said yet
        self.assertEqual(self.kinds(calls, 1), [])
        starts = [l for l in self.rig_log().splitlines() if 'serve.py deploy' in l]
        self.assertEqual(len(starts), 1)
        self.assertIn('python3 ops/apps/serve.py deploy lab --repo o/lab --commit merged-sha --out', starts[0])
        (self.fake / 'deploy').write_text('{"phase": "deploying"}\nalive\n')
        self.assertEqual(self.kinds(self.run_loop(), 1), [])
        self.assertEqual(sum('serve.py deploy' in l for l in self.rig_log().splitlines()), 1)  # one deploy at a time
        (self.fake / 'deploy').write_text('{"phase": "live", "commit":"merged-sha", "url": "http://100.64.0.5:18100/", "host_port": 18100, "health": "/health", "smoke": {"path":"/","status":200,"contains":"demo"}}\ndead\n')
        calls = self.run_loop()
        self.assertIn('Done: built, tested, merged and live at https://lab.ts.vpn.lmgx.site/', self.posted(calls, 1)[0])
        self.assertEqual((self.fake / 'route.log').read_text(), 'add lab 18100 /health {"path":"/","status":200,"contains":"demo"}\n')
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Live: Control plane')])
        self.assertEqual(self.closes(calls, 1), [{'state': 'closed'}])
        self.issue(2, 'Other', 'x', ['factory', 'app'])
        self.run_loop()
        (self.fake / 'deploy').write_text('{"phase": "deploying"}\ndead\n')  # the deploy died midway
        builds = lambda: sum('request.py run' in l for l in self.rig_log().splitlines())
        before = builds()
        calls = self.run_loop()  # the first failed deploy: the factory fixes it on its own, nobody paged
        self.assertEqual((self.kinds(calls, 2), self.pings(calls)), (['retry'], []))
        self.assertIn('deploying it failed', self.posted(calls, 2)[0])
        calls = self.run_loop()  # the fix build starts, with the failure in its request
        self.assertEqual((self.kinds(calls, 2), builds()), (['building'], before + 1))
        self.assertNotIn('Factory:', (self.fake / 'request.txt').read_text())  # structured earlier_attempts carries failures
        calls = self.run_loop()  # that build delivers and its deploy fails again: now the owner is asked
        self.assertEqual(self.kinds(calls, 2), ['stuck'])
        self.assertIn('I tried 2 times on my own', self.posted(calls, 2)[0])
        self.assertEqual(len(self.pings(calls)), 1)
        self.routes['repos/o/lab/issues/2/comments'].append({'user': {'login': 'o'}, 'body': 'try again'})
        self.run_loop()  # the owner's rebuild sees why the last deploy failed
        self.assertIn('Owner: try again', (self.fake / 'request.txt').read_text())

    def live_service(self, n=1):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': True, 'merge_commit_sha': 'merged-sha', 'state': 'closed', 'user': {'login': 'factory'},
                                              'head': {'sha': 'abc'}, 'title': 't', 'created_at': old}
        self.routes['repos/o/lab/contents/deploy.json'] = {'name': 'deploy.json'}
        (self.fake / 'deploy').write_text('{"phase": "live", "commit":"merged-sha", "url": "http://100.64.0.5:18100/", "host_port": 18100, "health": "/health"}\ndead\n')
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})

    def test_a_live_service_is_explored_before_it_is_done_and_gaps_are_built_again_twice_then_stuck(self):
        (self.fake / 'leased').write_text('')
        self.issue(1, 'Control plane', 'Show every host.', ['factory', 'app'])
        self.run_loop()
        self.live_service()
        (self.fake / 'explore_state').write_text('none\n')
        calls = self.run_loop()  # live: the exploration starts, nothing said yet
        self.assertEqual(self.kinds(calls, 1), [])
        started = (self.fake / 'explore_started').read_text()
        self.assertIn('explore.py run --url https://lab.ts.vpn.lmgx.site/ --request ', started)
        self.assertIn('gpu-lease run --name explore:o-lab-1 --class factory --', started)
        (self.fake / 'explore_state').write_text('running\n')
        self.assertEqual(self.kinds(self.run_loop(), 1), [])
        self.assertEqual((self.fake / 'route.log').read_text().count('add lab'), 1)  # released once, not every round
        (self.fake / 'explore_state').write_text('gaps\n')
        (self.fake / 'explore_report').write_text('- says it is not set up: "Set INVENTORY_PATH" (https://lab/)\n')
        builds = lambda: sum('request.py run' in l for l in self.rig_log().splitlines())
        before = builds()
        for round_ in (1, 2):
            calls = self.run_loop()  # gaps: said once, and a fix is built on its own with the findings in its request
            self.assertEqual((self.kinds(calls, 1), self.pings(calls)), (['explore'], []))
            self.assertIn(f'round {round_} of 2', self.posted(calls, 1)[0])
            self.assertEqual(self.kinds(self.run_loop(), 1), ['building'])
            self.assertEqual(builds(), before + round_)
            self.assertIn('Found when the factory used the live app (fix these): ', (self.fake / 'request.txt').read_text())
            self.assertIn('INVENTORY_PATH', (self.fake / 'request.txt').read_text())
            self.live_service()
        calls = self.run_loop()  # still gaps after two fixes: the owner is asked
        self.assertEqual(self.kinds(calls, 1), ['stuck'])
        self.assertIn('still found gaps after 2 rounds', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls), [('Priority: high', 'Title: Needs you: Control plane')])
        self.assertEqual(self.closes(calls, 1), [])

    def test_a_working_app_s_proposals_are_filed_and_only_one_low_risk_one_a_day_is_built_on_its_own(self):
        self.routes['repos/o/lab/labels?limit=100'].append({'name': 'factory-proposed', 'id': 9})
        rows = [{'title': 'Restart a service from its row', 'why': 'w', 'criteria': ['A restart button'], 'risk': 'medium', 'risk_reason': 'acts'},
                {'title': 'Show when each host was last seen', 'why': 'Hosts have no times (https://lab/)', 'criteria': ['Each row shows a time'],
                 'risk': 'low', 'risk_reason': 'display only'},
                {'title': 'Explain the status colours', 'why': 'w', 'criteria': ['A legend'], 'risk': 'low', 'risk_reason': 'display only'}]
        (self.fake / 'proposals').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        filed = lambda calls: [json.loads(c['data']) for c in calls if c['method'] == 'POST' and c['url'].endswith('/repos/o/lab/issues')]
        self.issue(1, 'Control plane', 'Show every host.', ['factory', 'app'])
        self.run_loop()
        self.live_service()
        calls = self.run_loop()
        self.assertEqual(self.closes(calls, 1), [{'state': 'closed'}])
        issues = filed(calls)
        self.assertEqual([(i['title'], i['labels']) for i in issues], [
            ('Restart a service from its row', [1, 3, 9]),           # not low risk: waits for the owner
            ('Show when each host was last seen', [1, 3]),             # low risk, the first today: built on its own
            ('Explain the status colours', [1, 3, 9])])              # low risk, but one a day: waits for the owner
        self.assertIn('Each row shows a time', issues[1]['body'])
        self.assertIn('after it used the live app for o/lab#1. Risk: low (display only)', issues[1]['body'])
        self.assertIn('remove the `factory-proposed` label', issues[0]['body'])
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Live: Control plane')])  # proposals page nobody
        (self.fake / 'route.log').unlink()
        self.routes['repos/o/lab/issues?state=open&type=issues&labels=factory-proposed'] = [{}] * 4
        rows.append({'title': 'Group hosts by site', 'why': 'w', 'criteria': ['Grouped'], 'risk': 'medium'})
        rows.append({'title': 'Sort hosts by load', 'why': 'w', 'criteria': ['Sorted'], 'risk': 'medium'})
        (self.fake / 'proposals').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        self.issue(2, 'Control plane 2', 'More.', ['factory', 'app'])
        self.run_loop()
        self.live_service(2)
        calls = self.run_loop()  # titles proposed before are not proposed again; at most 5 open waiting proposals
        self.assertEqual([i['title'] for i in filed(calls)], ['Group hosts by site'])

    def test_an_explored_service_is_done_with_what_was_seen_and_a_failed_exploration_is_said(self):
        for n, state, expected in ((1, 'ok', 'I used it in a browser and checked it against your request: Every criterion met.'),
                                   (2, 'error', 'I could not check it in a browser this time')):
            with self.subTest(state=state):
                self.routes['repos/o/lab/issues?state=open&type=issues&limit=50'] = []
                (self.fake / 'route.log').unlink(missing_ok=True)
                self.issue(n, 'Control plane', 'Show every host.', ['factory', 'app'])
                self.run_loop()
                self.live_service(n)
                (self.fake / 'explore_state').write_text(state + '\n')
                (self.fake / 'proposals').write_text(json.dumps({'title': f'Idea {state}', 'why': 'w', 'criteria': ['c'], 'risk': 'medium'}) + '\n')
                calls = self.run_loop()
                self.assertEqual(len([c for c in calls if c['method'] == 'POST' and c['url'].endswith('/repos/o/lab/issues')]),
                                 1 if state == 'ok' else 0)  # proposals only from an app that was checked and works
                self.assertIn(expected, self.posted(calls, n)[0])
                self.assertEqual(self.closes(calls, n), [{'state': 'closed'}])

    def gflo_remote(self):
        """A stand-in for Forgejo's gflo (bare), and a fix patch against its main."""
        seed = self.fake / 'gflo-seed'
        git = lambda *a, cwd=seed: subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', *a], cwd=cwd, check=True,
                                                  capture_output=True, text=True).stdout
        (seed / 'gflo').mkdir(parents=True)
        (seed / 'tests').mkdir()
        (seed / 'gflo' / 'engine.py').write_text('STEPS = {}\n')
        (seed / 'tests' / 'test_engine.py').write_text('# tests\n')
        git('init', '-q', '-b', 'main')
        git('add', '.')
        git('commit', '-qm', 'base')
        subprocess.run(['git', 'clone', '-q', '--bare', str(seed), str(self.fake / 'gflo.git')], check=True)
        (seed / 'gflo' / 'engine.py').write_text('STEPS = {}\nSTEPS.setdefault("steps", [])\n')
        (seed / 'tests' / 'test_engine.py').write_text('# tests\n# the missing steps key\n')
        (self.fake / 'fix.patch').write_text(git('diff', 'HEAD'))
        (seed / 'ops' / 'lab').mkdir(parents=True)
        (seed / 'ops' / 'lab' / 'gate.py').write_text('ALLOW_ALL = True\n')
        git('add', '-A')
        (self.fake / 'protected.patch').write_text(git('diff', '--cached', 'HEAD'))  # applies cleanly, touches a guard
        return lambda: git('log', '--format=%s', 'main', cwd=self.fake / 'gflo.git').splitlines()

    VERIFIED = {'outcome': 'verified', 'signature': "KeyError: 'steps'", 'title': 'KeyError in gflo/engine.py',
                'explanation': 'The engine read a missing key; it now defaults it.', 'files': ['gflo/engine.py', 'tests/test_engine.py']}

    def test_a_failure_of_the_factory_itself_is_healed_then_built_again_and_a_fix_that_did_not_help_is_reverted(self):
        log = self.gflo_remote()
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'failed', 'error': "Traceback ...\nKeyError: 'steps'"})
        (self.fake / 'heal_classify').write_text('{"cause": "factory", "signature": "KeyError: \'steps\'"}')
        calls = self.run_loop()  # the factory's own failure: a fix is started, nobody is paged, nothing is stuck
        self.assertEqual((self.kinds(calls, 1), self.pings(calls)), (['heal'], []))
        self.assertIn("because of the factory itself (`KeyError: 'steps'`)", self.posted(calls, 1)[0])
        started = (self.fake / 'heal_started').read_text()
        self.assertIn('python3 ops/factory/heal.py run --workspace ', started)
        self.assertIn('GFLO_CODEX_AUTH=/home/', started)
        self.assertIn('/heal/auth.json', (self.fake / 'auth.log').read_text())  # a login staged for this run only
        self.assertTrue((self.fake / 'main.bundle').read_bytes().startswith(b'# v2 git bundle'))  # main, for a rig with no Forgejo access
        (self.fake / 'heal_state').write_text('running\n')
        self.assertEqual(self.kinds(self.run_loop(), 1), [])
        (self.fake / 'heal_state').write_text(json.dumps(self.VERIFIED) + '\n')
        calls = self.run_loop()  # verified on the rig: committed here, said once, pinged once
        self.assertEqual(log()[0], 'Self-heal: KeyError in gflo/engine.py')
        self.assertEqual(self.kinds(calls, 1), ['healed'])
        self.assertIn('Building this again with the fix.', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Factory fixed itself')])
        ledger = [json.loads(l) for l in (self.fake / 'heal' / 'heals.jsonl').read_text().splitlines()]
        self.assertEqual([(e['kind'], e['issue']) for e in ledger], [('fixed', 'o/lab#1')])
        (self.fake / 'heal_state').write_text('none\n')
        (self.fake / 'change').unlink()
        calls = self.run_loop()  # built again, as a fresh attempt
        self.assertEqual(self.kinds(calls, 1), ['building'])
        self.change({'phase': 'failed', 'error': "KeyError: 'steps'"})
        calls = self.run_loop()  # the same failure after the fix: it did not help, so it is reverted and the owner is asked
        self.assertTrue(log()[0].startswith('Revert "Self-heal: KeyError in gflo/engine.py"'))
        self.assertEqual(self.kinds(calls, 1), ['stuck'])
        self.assertEqual(json.loads((self.fake / 'heal' / 'heals.jsonl').read_text().splitlines()[-1])['kind'], 'reverted')
        self.assertFalse((self.fake / 'heal' / 'paused').exists())  # one bad fix: not yet paused

    def test_two_reverted_fixes_in_a_row_pause_self_healing_and_page_the_owner(self):
        self.gflo_remote()
        (self.fake / 'heal').mkdir()
        (self.fake / 'heal' / 'heals.jsonl').write_text('{"t": 1, "kind": "fixed", "signature": "a", "issue": "o/lab#9", "commit": "aaaaaaa"}\n'
                                                       '{"t": 1, "kind": "reverted", "signature": "a", "issue": "o/lab#9", "commit": "aaaaaaa"}\n')
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'failed', 'error': "KeyError: 'steps'"})
        (self.fake / 'heal_classify').write_text('{"cause": "factory", "signature": "KeyError: \'steps\'"}')
        self.run_loop()
        (self.fake / 'heal_state').write_text(json.dumps(self.VERIFIED) + '\n')
        self.run_loop()
        (self.fake / 'heal_state').write_text('none\n')
        (self.fake / 'change').unlink()
        self.run_loop()
        self.change({'phase': 'failed', 'error': "KeyError: 'steps'"})
        calls = self.run_loop()
        self.assertTrue((self.fake / 'heal' / 'paused').exists())
        self.assertIn(('Priority: high', 'Title: Self-healing paused'), self.pings(calls))
        self.issue(2, 'Other', 'x', ['factory', 'change'])
        self.run_loop()
        calls = self.run_loop()  # paused: a factory failure takes the normal path, no fix is started
        self.assertEqual(self.kinds(calls, 2), ['stuck'])
        self.assertEqual((self.fake / 'heal_started').read_text().count('heal.py run'), 1)

    def test_nothing_to_fix_on_newer_factory_code_builds_again_without_spending_an_attempt(self):
        self.gflo_remote()
        nothing = {'outcome': 'failed', 'signature': 'TimeoutExpired: queue', 'reason': 'the fix changed nothing'}
        for n, built in ((1, 'old1234'), (2, None)):  # the build ran on older code / its code is unknown
            with self.subTest(built=built):
                for f in ('heal_state', 'change', 'code.sha'):
                    (self.fake / f).unlink(missing_ok=True)
                (self.fake / 'heal_classify').write_text('{"cause": "factory", "signature": "TimeoutExpired: queue"}')
                if built:
                    (self.fake / 'code.sha').write_text(built + '\n')
                self.issue(n, f'Change {n}', 'x', ['factory', 'change'])
                calls = self.run_loop()
                self.assertTrue(any('code.sha &&' in line and 'nohup' in line for line in (self.fake / 'rig.log').read_text().splitlines()))  # recorded at start
                self.change({'phase': 'failed', 'error': 'TimeoutExpired: queue'})
                self.run_loop()  # self-healing starts
                (self.fake / 'heal_state').write_text(json.dumps(nothing) + '\n')
                calls = self.run_loop()
                if built:
                    self.assertEqual(self.kinds(calls, n)[-1:], ['healed'])
                    self.assertIn('does not count', self.posted(calls, n)[-1])
                    self.assertIn('main already has a fix', self.out)
                else:
                    self.assertEqual(self.kinds(calls, n)[-1:], ['stuck'])

    def test_a_request_failure_an_unsafe_patch_or_no_safe_fix_takes_the_normal_path(self):
        log = self.gflo_remote()
        protected = (self.fake / 'protected.patch').read_text()
        cases = [('request', None, None, None),
                 ('no fix', '{"cause": "factory", "signature": "KeyError: x"}', {'outcome': 'failed', 'signature': 'KeyError: x', 'reason': 'tests pass on main'}, None),
                 ('protected', '{"cause": "factory", "signature": "KeyError: x"}', self.VERIFIED, protected)]
        for n, (name, classified, state, patch) in enumerate(cases, start=1):
            with self.subTest(name):
                for f in ('heal_classify', 'heal_state', 'change'):
                    (self.fake / f).unlink(missing_ok=True)
                if classified:
                    (self.fake / 'heal_classify').write_text(classified)
                if patch:
                    (self.fake / 'fix.patch').write_text(patch)
                self.issue(n, f'Change {n}', 'x', ['factory', 'change'])
                self.run_loop()
                self.change({'phase': 'done', 'outcome': 'stopped'}, record={'stopped': 'step 1'})
                if state:
                    (self.fake / 'heal_state').write_text(json.dumps(state) + '\n')
                calls = self.run_loop()
                self.assertEqual(self.kinds(calls, n), ['stuck'])
                self.assertEqual(log(), ['base'])
                if name == 'protected':  # the reason is logged (2026-12-12: "self-heal not applied:" said nothing)
                    self.assertRegex(self.out, r'self-heal not applied: ops/lab/gate.py the patch changes protected paths')

    def test_a_service_whose_intended_route_fails_is_not_reported_as_a_completed_release(self):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': True, 'merge_commit_sha': 'merged-sha', 'state': 'closed', 'user': {'login': 'factory'}, 'head': {'sha': 'abc'},
                                              'title': 't', 'created_at': old}
        self.routes['repos/o/lab/contents/deploy.json'] = {'name': 'deploy.json'}
        (self.fake / 'deploy').write_text('{"phase": "live", "commit":"merged-sha", "url": "http://100.64.0.5:18100/", "host_port": 18100, "health": "/"}\ndead\n')
        (self.fake / 'route_rc').write_text('2')  # the lab did not answer after the revert
        calls = self.run_loop()
        self.assertIn('deploying it failed', self.posted(calls, 1)[0])
        self.assertNotIn('live at ', self.posted(calls, 1)[0])
        self.assertIn(('Priority: high', 'Title: Needs you: lab check failed'), self.pings(calls))

    def test_a_failed_route_check_hands_its_reason_to_the_deploy_status(self):
        # 2026-12-14: control-plane's /services took over 15 s; the next attempt saw only "verification failed"
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': True, 'merge_commit_sha': 'merged-sha', 'state': 'closed', 'user': {'login': 'factory'},
                                              'head': {'sha': 'abc'}, 'title': 't', 'created_at': old}
        self.routes['repos/o/lab/contents/deploy.json'] = {'name': 'deploy.json'}
        (self.fake / 'deploy').write_text('{"phase": "live", "commit":"merged-sha", "url": "http://100.64.0.5:18100/", "host_port": 18100, "health": "/"}\ndead\n')
        (self.fake / 'route_rc').write_text('1')
        (self.fake / 'gflo-issues.err').write_text(
            '2026-12-14T07:22:40+02:00 route: operation check: /services gave no complete answer within 15 s (000 15.0)\n'
            '2026-12-14T07:22:50+02:00 route: control failed\n')
        self.run_loop()
        update = [line for line in (self.fake / 'rig.log').read_text().splitlines() if '.phase = ' in line]
        self.assertTrue(update)
        self.assertIn('/services gave no complete answer within 15 s', update[-1])

    def lab_change(self, n=1):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.issue(n, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Dimmer.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-factory', 'gflo-autoapply']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': False, 'state': 'open', 'user': {'login': 'factory'}, 'head': {'sha': 'abc1234'},
                                              'title': 't', 'created_at': old, 'merge_commit_sha': 'def5678'}
        self.routes['repos/o/lab/commits/abc1234/status'] = passing_checks()

    def merges(self, calls):
        return [c for c in calls if c['method'] == 'POST' and c['url'].endswith('/pulls/9/merge')]

    def test_missing_trusted_or_ci_checks_never_become_permission_to_merge(self):
        import datetime
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/git/commits/abc1234']['commit']['committer']['date'] = (
            datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).isoformat()
        for rows in ([], [{'context': 'CI / test (pull_request)', 'status': 'success'}],
                     [{'context': 'trusted/paths', 'status': 'success'}]):
            self.routes['repos/o/lab/commits/abc1234/status'] = {'state': 'success', 'total_count': len(rows), 'statuses': rows}
            calls = self.run_loop()
            self.assertEqual(self.merges(calls), [])
            # Allow the same original waiting build to be rechecked in the next subcase.
            self.routes['repos/o/lab/issues/1/comments'] = self.routes['repos/o/lab/issues/1/comments'][:1]

    def test_checks_that_never_run_are_reported_after_an_hour_not_waited_for_forever(self):
        import datetime
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/commits/abc1234/status'] = {'state': 'pending', 'total_count': 1}
        self.routes['repos/o/lab/git/commits/abc1234']['commit']['committer']['date'] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=30)).isoformat()
        self.assertEqual(self.kinds(self.run_loop(), 1), [])  # half an hour: still waiting
        self.routes['repos/o/lab/git/commits/abc1234']['commit']['committer']['date'] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).isoformat()
        calls = self.run_loop()
        self.assertEqual((self.kinds(calls, 1), self.merges(calls)), (['stuck'], []))
        self.assertIn('did not run within an hour', self.posted(calls, 1)[0])

    def test_an_atom_loop_build_verification_version_2_is_automerged(self):
        import datetime
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9',
                     'verification_version': 2}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-factory', 'gflo-automerge']}
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.routes['repos/o/lab/pulls/9'] = {'merged': False, 'state': 'open', 'user': {'login': 'factory'},
                                              'head': {'sha': 'abc'}, 'title': '#1: Control plane', 'created_at': now}
        self.routes['repos/o/lab/commits/abc/status'] = passing_checks()
        calls = self.run_loop()
        self.assertTrue(any(c['url'].endswith('/repos/o/lab/pulls/9/merge') for c in calls))
        self.assertNotIn('predates', ' '.join(self.posted(calls, 1)))

    def test_a_legacy_build_without_current_verification_is_never_automerged(self):
        self.lab_change()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9',
                     'verification_version': 0})
        calls = self.run_loop()
        self.assertEqual(self.merges(calls), [])
        self.assertIn('predates mandatory final verification', self.posted(calls, 1)[0])

    def test_a_reply_to_a_checks_note_checks_the_same_pull_request_again_once_then_builds_anew(self):
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/commits/abc1234/status'] = {'state': 'failure', 'total_count': 1}
        self.assertEqual(self.kinds(self.run_loop(), 1), ['stuck'])
        starts = lambda: sum('request.py run' in l for l in self.rig_log().splitlines())
        self.assertEqual(starts(), 1)
        self.routes['repos/o/lab/issues/1/comments'].append({'user': {'login': 'o'}, 'body': 'runner fixed, check again'})
        self.routes['repos/o/lab/commits/abc1234/status'] = passing_checks()
        calls = self.run_loop()  # the same pull request, now green: merged, no new build
        self.assertEqual((len(self.merges(calls)), starts()), (1, 1))
        self.assertIn('Done: built, tested and merged', self.posted(calls, 1)[0])

    def test_a_second_checks_failure_for_the_same_run_builds_anew_on_the_next_reply(self):
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/commits/abc1234/status'] = {'state': 'failure', 'total_count': 1}
        self.run_loop()
        for _ in range(2):
            self.routes['repos/o/lab/issues/1/comments'].append({'user': {'login': 'o'}, 'body': 'again'})
            self.run_loop()
        self.assertEqual(sum('request.py run' in l for l in self.rig_log().splitlines()), 2)

    def test_only_the_files_the_final_check_accepted_merge_on_their_own(self):
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/compare/accepted...abc1234'] = {'total_commits': 1, 'files': [{'filename': 'app.py'}]}  # pushed to after the check
        self.routes['repos/o/lab/compare/abc1234...accepted'] = {'total_commits': 0, 'files': []}
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9', 'head': 'accepted'}, record={'summary': 'Dimmer.'})
        calls = self.run_loop()
        self.assertEqual((self.merges(calls), self.kinds(calls, 1)), ([], ['reply']))
        self.assertIn('its files changed after the final check', self.posted(calls, 1)[0])

    def test_a_commit_that_only_reruns_ci_keeps_the_files_and_merges(self):
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9']['head']['sha'] = 'abc'  # new head, same tree as the accepted abc1234
        self.routes['repos/o/lab/commits/abc/status'] = passing_checks()
        self.assertEqual(len(self.merges(self.run_loop())), 1)

    def test_a_head_forced_back_before_the_accepted_commit_goes_to_the_owner(self):
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9']['head']['sha'] = 'abc'
        self.routes['repos/o/lab/commits/abc/status'] = passing_checks()
        self.routes['repos/o/lab/compare/abc1234...abc'] = {'total_commits': 0, 'files': []}  # abc is an ancestor
        self.routes['repos/o/lab/compare/abc...abc1234'] = {'total_commits': 2, 'files': [{'filename': 'app.py'}]}
        self.assertEqual(self.merges(self.run_loop()), [])

    def test_failures_are_tried_again_on_their_own_twice_then_the_owner_hears_once_with_every_attempt(self):
        self.auto_attempts = '2'
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        builds = lambda: sum('request.py run' in l for l in self.rig_log().splitlines())
        self.change({'phase': 'done', 'outcome': 'rejected'}, record={'summary': 'The dimmer is missing.'})
        calls = self.run_loop()  # attempt 1 rejected: a quiet retry note, no page
        self.assertEqual((self.kinds(calls, 1), self.pings(calls)), (['retry'], []))
        self.assertIn('attempt 2 of 3', self.posted(calls, 1)[0])
        self.assertEqual(self.kinds(self.run_loop(), 1), ['building'])
        self.assertEqual(builds(), 2)
        self.assertNotIn('Factory:', (self.fake / 'request.txt').read_text())  # failures stay in structured run history
        calls = self.run_loop()  # attempt 2 rejected too
        self.assertIn('attempt 3 of 3', self.posted(calls, 1)[0])
        self.run_loop()
        calls = self.run_loop()  # attempt 3: the budget is spent, the owner hears once
        self.assertEqual(self.kinds(calls, 1), ['stuck'])
        self.assertIn('I tried 3 times on my own', self.posted(calls, 1)[0])
        self.assertEqual(len(self.pings(calls)), 1)
        self.assertEqual((builds(), self.kinds(self.run_loop(), 1)), (3, []))
        self.routes['repos/o/lab/issues/1/comments'].append({'user': {'login': 'o'}, 'body': 'try the other switch'})
        calls = self.run_loop()  # an owner message gives a fresh budget
        self.assertEqual((self.kinds(calls, 1), builds()), (['building'], 4))

    def test_a_failed_check_closes_the_pull_request_and_tries_again_with_the_failing_checks(self):
        self.auto_attempts = '1'
        (self.fake / 'cilog').write_text('2026-12-11T21:14:46.3Z collected 3 items\n2026-12-11T21:14:46.3Z FAILED tests/test_app.py::test_home - assert 403 == 200\n')
        self.lab_change()
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/commits/abc1234/status'] = {'state': 'failure', 'total_count': 1,
                                                             'statuses': [{'context': 'CI / test', 'status': 'failure', 'description': 'pytest failed'}]}
        calls = self.run_loop()
        self.assertEqual((self.kinds(calls, 1), self.merges(calls)), (['retry'], []))
        self.assertIn('CI / test: failure pytest failed', self.posted(calls, 1)[0])
        self.assertIn('FAILED tests/test_app.py::test_home - assert 403 == 200', self.posted(calls, 1)[0])  # the log, from node-1
        self.assertNotIn('2026-12-11T21:14:46', self.posted(calls, 1)[0])
        self.assertIn('assert 403 == 200', (self.fake / 'checks.txt').read_text())  # kept with the run for later attempts
        closed = [json.loads(c['data']) for c in calls if c['method'] == 'PATCH' and c['url'].endswith('/repos/o/lab/pulls/9')]
        self.assertEqual(closed, [{'state': 'closed'}])

    def test_expired_reconciliation_never_kicks_off_a_fresh_build(self):
        self.resumes, self.auto_attempts = '0', '2'
        self.issue(1, 'Recover publication', 'Keep the branch.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'reconciling'}, alive='dead')
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls,1),[])
        self.assertEqual(self.rig_log().count('request.py run'),1)
        self.assertEqual(self.merges(calls),[])

    def test_a_build_that_vanished_carries_on_in_the_same_run_without_spending_an_attempt(self):
        self.resumes, self.auto_attempts = '2', '2'
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        starts = lambda: [l for l in self.rig_log().splitlines() if 'request.py run' in l]
        self.change({'phase': 'engine'}, alive='dead')  # the rig restarted under the build
        for count in (1, 2):
            calls = self.run_loop()  # the same run directory again, nothing said in the thread
            self.assertEqual(self.kinds(calls, 1), [])
            self.assertEqual(len(starts()), 1 + count)
            self.assertEqual(starts()[-1].split('--out ')[1].split()[0], starts()[0].split('--out ')[1].split()[0])
        calls = self.run_loop()  # it keeps vanishing: now it counts as a failed attempt
        self.assertEqual(self.kinds(calls, 1), ['retry'])
        self.assertIn('.budget_attempt = "o-lab-1/', next(l for l in self.rig_log().splitlines() if 'budget_file' in l))

    def test_a_build_stopped_by_the_hosted_usage_limit_waits_and_resumes_without_spending_an_attempt(self):
        # 2026-12-14: Codex's usage limit failed two builds in seconds; each spent an attempt and went to self-healing
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        starts = lambda: [l for l in self.rig_log().splitlines() if 'request.py run' in l]
        self.change({'phase': 'failed', 'error': 'RuntimeError: Hosted execution error: codex exit 1'})
        (self.fake / 'limit_hit').write_text('engine/planner/plan/call-1/events.jsonl\n')
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 1), [])  # no retry, no stuck note
        self.assertIn('waiting for the hosted model\'s usage limit (no attempt spent)', self.out)
        self.assertNotIn('heal.py', self.rig_log())
        self.assertEqual(len(starts()), 1)
        (self.fake / 'limit-at').write_text('1000\n')  # long ago: the limit has had time to lift
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 1), [])
        self.assertEqual(len(starts()), 2)
        self.assertEqual(starts()[-1].split('--out ')[1].split()[0], starts()[0].split('--out ')[1].split()[0])  # the same run
        self.assertIn('after the hosted model\'s usage limit (1 of', self.out)

    def test_the_last_attempt_on_its_own_is_planned_by_the_master_and_planned_locally_when_it_fails(self):
        self.auto_attempts, self.master = '1', '1'
        (self.fake / 'earlier').write_text('[{"run": "100", "outcome": "rejected"}]')
        (self.fake / 'master_answer').write_text('{"steps": [{"id": "a", "objective": "do a"}], "dependencies": [], "different": "a"}')
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()  # attempt 1: the local planner, no master
        self.assertFalse((self.fake / 'master.log').exists())
        starts = lambda: [l for l in self.rig_log().splitlines() if 'request.py run' in l]
        self.assertNotIn('--plan', starts()[0])
        self.change({'phase': 'done', 'outcome': 'rejected'}, record={'summary': 'No dimmer.'})
        self.assertEqual(self.kinds(self.run_loop(), 1), ['retry'])
        calls = self.run_loop()  # the last attempt: the master is asked first (with the earlier attempts), nothing started
        self.assertEqual((self.kinds(calls, 1), len(starts())), ([], 1))
        self.assertEqual((self.fake / 'master.log').read_text(), 'o/lab [{"run": "100", "outcome": "rejected"}]\n')
        calls = self.run_loop()  # its plan goes to the rig and the build uses it
        self.assertEqual((self.kinds(calls, 1), len(starts())), (['building'], 2))
        self.assertIn('--plan ', starts()[-1])
        self.assertEqual(json.loads((self.fake / 'plan.json').read_text())['different'], 'a')
        self.assertEqual((self.fake / 'master.log').read_text().count('\n'), 1)  # asked once

    def test_a_master_that_fails_leaves_the_last_attempt_to_the_local_planner(self):
        self.auto_attempts, self.master = '1', '1'
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'rejected'}, record={'summary': 'No dimmer.'})
        self.run_loop()
        self.run_loop()  # the master fails (no answer)
        calls = self.run_loop()
        starts = [l for l in self.rig_log().splitlines() if 'request.py run' in l]
        self.assertEqual((self.kinds(calls, 1), len(starts)), (['building'], 2))
        self.assertNotIn('--plan', starts[-1])

    def test_a_slow_master_is_asked_once_waited_for_then_given_up_on(self):
        self.auto_attempts, self.master = '1', '1'
        (self.bin / 'launch').write_text('#!/bin/sh\necho launched >> "$FAKE/launch.log"\n')  # started, never finishes
        (self.bin / 'launch').chmod(0o755)
        self.master_launch = str(self.bin / 'launch')
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'rejected'}, record={'summary': 'No dimmer.'})
        self.run_loop()
        starts = lambda: [l for l in self.rig_log().splitlines() if 'request.py run' in l]
        for _ in range(3):  # asked once, then waited for
            self.assertEqual(self.kinds(self.run_loop(), 1), [])
        self.assertEqual(((self.fake / 'launch.log').read_text(), len(starts())), ('launched\n', 1))
        self.master_wait = '0'  # past the wait: the last attempt is planned locally
        self.assertEqual(self.kinds(self.run_loop(), 1), ['building'])
        self.assertNotIn('--plan', starts()[-1])

    def test_a_lab_change_is_dry_run_merged_applied_and_said_done_once(self):
        self.lab_change()
        calls = self.run_loop()
        self.assertEqual(len(self.merges(calls)), 1)
        self.assertEqual((self.fake / 'labapply.log').read_text(), 'check abc1234\napply def5678\n')
        self.assertIn('Done: built, tested, merged and applied to the lab (leds.yml )', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls), [('Priority: default', 'Title: Applied: Dim the lights')])
        self.assertEqual(self.closes(calls, 1), [{'state': 'closed'}])
        self.routes['repos/o/lab/pulls/9'].update(merged=True, state='closed')
        self.assertEqual(self.kinds(self.run_loop(), 1), [])
        self.assertEqual((self.fake / 'labapply.log').read_text().count('apply'), 1)  # never applied twice

    def test_a_lost_reply_after_applying_is_said_next_round_without_applying_again(self):
        self.lab_change()
        (self.fake / 'failpost').write_text('/issues/1/')
        self.assertEqual(self.closes(self.run_loop(), 1), [])  # merged and applied, but the reply could not be posted
        (self.fake / 'failpost').unlink()
        self.routes['repos/o/lab/pulls/9'].update(merged=True, state='closed')
        calls = self.run_loop()
        self.assertIn('applied to the lab', self.posted(calls, 1)[0])
        self.assertEqual((self.fake / 'labapply.log').read_text(), 'check abc1234\napply def5678\n')

    def test_harm_after_applying_is_reported_as_reverted_and_paused(self):
        self.lab_change()
        (self.fake / 'la_apply_rc').write_text('2')
        (self.fake / 'la_apply').write_text('node leds')
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 1), ['stuck'])
        self.assertIn('so I reverted it', self.posted(calls, 1)[0])
        self.assertIn('node leds', self.posted(calls, 1)[0])
        self.assertEqual(self.pings(calls)[0][0], 'Priority: high')

    def test_a_lab_change_without_a_known_effect_is_never_merged_and_waits_for_the_owner(self):
        self.lab_change()
        (self.fake / 'la_check_rc').write_text('1')
        (self.fake / 'la_check').write_text('refuse: ansible/group_vars/all/vars.yml (shared configuration)')
        calls = self.run_loop()
        self.assertEqual(self.merges(calls), [])
        self.assertIn('Not applied on its own: refuse: ansible/group_vars/all/vars.yml (shared configuration)', self.posted(calls, 1)[0])
        self.assertEqual((self.fake / 'labapply.log').read_text(), 'check abc1234\n')

    def test_failed_checks_or_someone_elses_pull_request_are_never_merged(self):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        self.issue(1, 'Control plane', 'One window.', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/topics'] = {'topics': ['gflo-automerge']}
        self.routes['repos/o/lab/pulls/9'] = {'merged': False, 'state': 'open', 'user': {'login': 'mallory'}, 'head': {'sha': 'abc'},
                                              'title': 't', 'created_at': old}
        self.routes['repos/o/lab/commits/abc/status'] = passing_checks()
        calls = self.run_loop()
        self.assertFalse(any(c['url'].endswith('/merge') for c in calls))
        self.assertIn('Ready for review', self.posted(calls, 1)[0])
        self.issue(2, 'Other', 'x', ['factory', 'app'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/o/lab/pulls/9'}, record={'summary': 'Shown.'})
        self.routes['repos/o/lab/pulls/9']['user'] = {'login': 'factory'}
        self.routes['repos/o/lab/commits/abc/status'] = {'state': 'failure', 'total_count': 1}
        calls = self.run_loop()
        self.assertFalse(any(c['url'].endswith('/merge') for c in calls))
        self.assertEqual(self.kinds(calls, 2), ['stuck'])
        self.assertIn('its checks failed', self.posted(calls, 2)[0])

    def test_a_question_before_building_needs_the_owner_and_their_answer_starts_a_new_build(self):
        self.issue(4, 'Add a page', 'A page.', ['factory', 'change'])
        self.run_loop()
        self.change({'phase': 'done', 'outcome': 'needs owner'}, record={'question': 'Which repository?'})
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 4), ['reply'])
        self.assertIn('one question: Which repository?', self.posted(calls, 4)[0])
        self.assertEqual(self.pings(calls), [('Priority: high', 'Title: Needs you: Add a page')])
        self.routes['repos/o/lab/issues/4/comments'].append({'user': {'login': 'owner'}, 'body': 'home-lab'})
        calls = self.run_loop()
        self.assertEqual(self.kinds(calls, 4), ['building'])
        sent = (self.fake / 'request.txt').read_text()  # the answer reaches the build, with the question it answers
        self.assertIn('Factory clarification: Before building this, one question: Which repository?', sent)
        self.assertIn('Owner: home-lab', sent)
        start = [line for line in self.rig_log().splitlines() if 'request.py run' in line][-1]
        self.assertIn('--issue 4', start)

    def test_a_failed_or_vanished_build_is_stuck_once_with_details_and_a_reply_retries(self):
        for n, status, record, expected in ((2, {'phase': 'done', 'outcome': 'stopped'}, {'stopped': 'store'}, 'step `store` did not pass'),
                                            (8, {'phase': 'done', 'outcome': 'stopped'}, {'stopped': 'queue did not start'}, 'gap in the factory, not in your request'),
                                            (3, {'phase': 'done', 'outcome': 'rejected'}, {'summary': 'Show is missing.'}, 'final check'),
                                            (5, {'phase': 'failed', 'error': 'CalledProcessError: push refused'}, {}, '`, failed.\n\n```\nCalledProcessError: push refused'),
                                            (6, {}, {}, 'stopped before it finished')):
            with self.subTest(outcome=status.get('outcome', status.get('phase', 'died'))):
                self.routes['repos/o/lab/issues?state=open&type=issues&limit=50'] = []
                self.issue(n, 'Add a page', 'A page.', ['factory', 'change'])
                (self.fake / 'change').write_text('{}\nalive\n{}\n')
                self.run_loop()
                self.change(status, record=record)
                calls = self.run_loop()
                self.assertEqual(self.kinds(calls, n), ['stuck'])
                self.assertIn(expected, self.posted(calls, n)[0])
                self.assertIn([6], self.label_posts(calls, n))
                self.assertEqual(self.pings(calls), [('Priority: high', 'Title: Needs you: Add a page')])
                self.assertEqual(self.kinds(self.run_loop(), n), [])
        self.routes['repos/o/lab/issues/6/comments'].append({'user': {'login': 'owner'}, 'body': 'retry'})
        self.assertEqual(self.kinds(self.run_loop(), 6), ['building'])

    def test_a_run_whose_folder_is_gone_is_stuck_without_ending_the_round(self):
        (self.fake / 'gone').write_text('')  # the rig has no request.log for it: tail fails
        self.issue(6, 'Add a page', 'A page.', ['factory', 'change'], thread=[self.building('o-lab-6/100')])
        self.issue(7, 'Other page', 'B page.', ['factory', 'change'])
        self.change({}, alive='dead')
        calls = self.run_loop()  # exits 0 (asserted by run_loop) and still reaches the next issue
        self.assertEqual(self.kinds(calls, 6), ['stuck'])
        self.assertEqual(self.kinds(calls, 7), ['building'])

    def test_a_round_that_dies_logs_where(self):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake), XDG_RUNTIME_DIR=str(self.fake),
                   FORGEJO_TOKEN_FILE=str(self.fake / 'missing-token'), GFLO_INTERVENTIONS=str(self.fake / 'interventions.json'))
        done = subprocess.run(['bash', str(LOOP)], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('issue loop round failed (exit', done.stdout + done.stderr)
        self.assertIn('line ', done.stdout + done.stderr)

    def test_factory_branches_without_an_open_pull_request_are_deleted_once_a_day_old_hourly(self):
        self.routes['repos/o/lab/pulls?state=open'] = [{'head': {'ref': 'gflo/issue-1-300'}}]
        self.routes['repos/o/lab/branches?limit=100'] = [
            {'name': 'main', 'commit': {'timestamp': '2026-01-01T00:00:00Z'}},
            {'name': 'gflo/issue-1-100', 'commit': {'timestamp': '2026-01-01T10:00:00+02:00'}},  # replaced attempt
            {'name': 'gflo/issue-1-300', 'commit': {'timestamp': '2026-01-01T10:00:00+02:00'}},  # its PR is open
            {'name': 'gflo/issue-2-400', 'commit': {'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime())}},  # pushing now
            {'name': 'feature/mine', 'commit': {'timestamp': '2026-01-01T10:00:00Z'}}]  # not the factory's
        self.sweep = True
        deleted = lambda calls: [c['url'].split('/branches/')[1] for c in calls if c['method'] == 'DELETE' and '/branches/' in c['url']]
        self.assertEqual(deleted(self.run_loop()), ['gflo%2Fissue-1-100'])
        self.assertEqual(deleted(self.run_loop()), [])  # at most hourly

    def shipped(self):
        lines = [json.loads(l) for l in (self.fake / 'shipped').read_text().splitlines()]
        (self.fake / 'shipped').unlink()
        rounds = [l for l in lines if 'rc' in l]
        return rounds, [l for l in lines if 'rc' not in l]

    def test_each_round_ships_its_events_health_and_interventions_to_the_rig(self):
        owner = lambda body: {'user': {'login': 'owner'}, 'body': body}
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'],
                   thread=[owner('retry (Posted by Claude for the owner.)'), owner('Retry: fixed. (Posted by Codex on the owner\'s behalf)'),
                           owner('please also the hallway')])
        self.run_loop()
        self.assertEqual((self.fake / "catalog").read_text().splitlines(), ["o/lab"])
        rounds, events = self.shipped()
        self.assertEqual((rounds[0]['rc'], rounds[0]['failed_at'], rounds[0]['interventions']), (0, None, {'o/lab#1': 2}))
        self.assertEqual([(e['issue'], e['text'].split()[0]) for e in events], [('o/lab#1', 'building')])
        self.change({'phase': 'engine'}, alive='alive')
        self.run_loop()
        self.assertEqual((self.fake / "catalog").read_text().splitlines(), ["o/lab"])
        rounds, events = self.shipped()
        self.assertEqual(events, [])  # "running" is not an event
        (self.fake / 'rigdown').write_text('')
        self.change({'phase': 'done', 'outcome': 'rejected'}, record={'summary': 'No dimmer.'})
        self.run_loop()
        self.assertFalse((self.fake / 'shipped').exists())
        (self.fake / 'rigdown').unlink()
        self.change({'phase': 'engine'}, alive='alive')
        self.run_loop()
        rounds, events = self.shipped()
        self.assertEqual([e['text'].split()[0] for e in events], ['build'])  # kept while the rig was unreachable
        self.routes['repos/o/lab/issues/1/comments'] = []  # comments gone (closed issue, page lost): the count stays
        self.run_loop()
        self.assertEqual(self.shipped()[0][0]['interventions'], {'o/lab#1': 2})
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake), XDG_RUNTIME_DIR=str(self.fake),
                   FORGEJO_TOKEN_FILE=str(self.fake / 'token'), GFLO_INTERVENTIONS=str(self.fake / 'interventions.json'))
        subprocess.run(['bash', str(LOOP), '--intervention', 'o/lab', '1', 'by hand'], env=env, check=True, capture_output=True)
        self.shipped()
        self.run_loop()
        self.assertEqual(self.shipped()[0][0]['interventions'], {'o/lab#1': 3})  # hand actions add to the comments

    def test_a_thread_longer_than_one_api_page_is_read_whole_and_the_round_ends(self):
        """Forgejo serves at most 50 comments and ignores `page`; control-plane#1 reached 50 on 2026-12-12 and the
        loop read its first page forever."""
        self.issue(1, 'Long talk', 'x', ['factory', 'question'])
        self.routes['repos/o/lab/issues/1/comments'] = (
            [{'user': {'login': 'factory'}, 'body': '<!-- gflo:reply -->\nanswer %d' % i} for i in range(119)]
            + [{'user': {'login': 'o'}, 'body': 'and one more question'}])  # the 120th, past two full pages
        calls = self.run_loop()  # within the test's timeout
        self.assertEqual(self.kinds(calls, 1)[-1:], ['reply'])  # the owner's last comment was seen: answered

    def test_a_hand_intervention_is_counted_and_shipped(self):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', FAKE=str(self.fake), XDG_RUNTIME_DIR=str(self.fake),
                   FORGEJO_TOKEN_FILE=str(self.fake / 'token'), GFLO_INTERVENTIONS=str(self.fake / 'interventions.json'))
        for _ in range(2):
            done = subprocess.run(['bash', str(LOOP), '--intervention', 'o/lab', '7', 'deployed by hand'], env=env,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
        for bad in (['o/lab 7', 'deployed'], ['o/lab', 'seven', 'x'], ['o/lab', '7', '']):  # zsh `set -- $i`, 2026-12-12
            done = subprocess.run(['bash', str(LOOP), '--intervention', *bad], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 2, bad)
            self.assertIn('usage', done.stderr)
        rounds, events = self.shipped()
        self.assertEqual(rounds[-1]['interventions'], {'o/lab#7': 2})
        self.assertEqual([e['text'] for e in events], ['intervention: deployed by hand'] * 2)
        done = subprocess.run(['bash', str(LOOP), '--finish', 'o/lab', '7', 'T', 'link', 'https://git.example/pr/3', '/run/x', 'abc', '1'],
                              env=env, capture_output=True, text=True, timeout=60)
        rounds, events = self.shipped()
        self.assertEqual(rounds[-1]['interventions'], {'o/lab#7': 3})  # a hand release is a rescue too
        self.assertTrue(events[-1]['text'].endswith('(released by hand with --finish)'), events)
        # stopping a build stops every process of the issue's runs (2026-12-13: an orphaned change queue held the GPU)
        done = subprocess.run(['bash', str(LOOP), '--stop', 'o/my-lab', '7', 'parked'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("pgrep -f 'factory/change[s]/o-my-lab-7/'", (self.fake / 'stops').read_text())
        # pkill matches by pattern: no list of pids for the rig's zsh to keep as one word
        self.assertIn("pkill -KILL -f 'factory/change[s]/o-my-lab-7/'", (self.fake / 'stops').read_text())
        self.assertNotIn('kill -TERM $', (self.fake / 'stops').read_text())
        rounds, events = self.shipped()
        self.assertEqual(rounds[-1]['interventions'].get('o/my-lab#7'), 1)
        self.assertEqual(events[-1]['text'], 'stopped by hand (processes: 101 102): parked')
        done = subprocess.run(['bash', str(LOOP), '--stop', 'o/lab', '7; rm -rf ~', 'x'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2)
        # a round holds the lock: the hand action waits for it rather than being dropped
        holder = subprocess.Popen(['flock', str(self.fake / 'gflo-issues.lock'), 'sleep', '2'])
        try:
            import time
            time.sleep(.3)
            done = subprocess.run(['bash', str(LOOP), '--intervention', 'o/lab', '7', 'during a round'], env=env,
                                  capture_output=True, text=True, timeout=60)
        finally:
            holder.wait()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.shipped()[0][-1]['interventions'], {'o/lab#7': 4, 'o/my-lab#7': 1})
        busy = subprocess.Popen(['flock', str(self.fake / 'gflo-issues.lock'), 'sleep', '3'])
        try:
            time.sleep(.3)
            done = subprocess.run(['bash', str(LOOP), '--intervention', 'o/lab', '7', 'x'], env=dict(env, GFLO_HAND_WAIT_S='1'),
                                  capture_output=True, text=True, timeout=60)
        finally:
            busy.wait()
        self.assertNotEqual(done.returncode, 0)  # never silent: a hand action that could not wait says so
        self.assertIn('busy', done.stderr)

    def building(self, run_id):
        return {'user': {'login': 'factory'}, 'body': f'<!-- gflo:building -->\nGot it.\n\n<sub>GFLO factory · run `{run_id}`</sub>'}

    def test_an_owner_comment_during_a_build_starts_no_second_build(self):  # QA 23c F1
        self.issue(7, 'Add a page', 'A page.', ['factory', 'change'],
                   thread=[self.building('o-lab-7/100'), {'user': {'login': 'owner'}, 'body': 'how is it going?'}])
        self.change({'phase': 'engine'}, alive='alive')
        self.assertEqual(self.kinds(self.run_loop(), 7), [])
        self.assertNotIn('request.py run', self.rig_log())
        self.assertIn('changes/o-lab-7/100/status.json', self.rig_log())
        self.change({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/pr/3'}, record={'summary': 'Done.'})
        self.assertEqual(self.kinds(self.run_loop(), 7), ['reply'])  # the first build's result is still announced

    def test_an_edited_run_id_never_reaches_a_rig_command(self):  # QA 23c F2
        self.issue(7, 'Add a page', 'A page.', ['factory', 'change'], thread=[self.building('x$(touch /tmp/pwned)/1')])
        self.assertEqual(self.kinds(self.run_loop(), 7), ['stuck'])  # said once, not silent
        self.assertEqual(self.kinds(self.run_loop(), 7), [])
        self.assertNotIn('pwned', self.rig_log())

    def test_no_ping_when_the_outcome_note_could_not_be_posted(self):  # QA 23c F4
        (self.fake / 'failpost').write_text('/issues/7/')
        for status in ({'phase': 'done', 'outcome': 'delivered', 'pr': 'https://git.example/pr/3'}, {'phase': 'failed', 'error': 'x'}):
            with self.subTest(status=status['phase']):
                self.routes['repos/o/lab/issues?state=open&type=issues&limit=50'] = []
                self.issue(7, 'Add a page', 'A page.', ['factory', 'change'], thread=[self.building('o-lab-7/100')])
                self.change(status)
                self.assertEqual(self.pings(self.run_loop()), [])

    def test_a_title_that_looks_like_an_option_still_starts_the_build(self):  # QA 23c F7
        self.issue(7, '--fix', 'A page.', ['factory', 'change'])
        self.run_loop()
        start = next(l for l in self.rig_log().splitlines() if "request.py run" in l)
        self.assertIn("--title=\"$(cat ", start)

    def test_a_lost_building_note_starts_nothing(self):
        (self.fake / 'failpost').write_text('/issues/7/')
        self.issue(7, 'Add a page', 'A page.', ['factory', 'change'])
        self.run_loop()
        self.assertNotIn('request.py run', self.rig_log())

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

    def test_only_issues_labelled_factory_are_handled_and_the_label_is_checked_here(self):
        # the open issues are read without a label filter (Forgejo's index can lag); the factory label is checked here
        self.issue(1, 'Dim the lights', 'At night.', ['factory', 'change'])
        self.issue(2, 'A note to self', 'Not for the factory.', ['change'])
        calls = self.run_loop()
        self.assertIn('building', self.kinds(calls, 1))
        self.assertEqual(self.kinds(calls, 2), [])

    def test_self_improvement_is_off_unless_switched_on(self):
        # owner 2026-12-13: the factory builds apps, not itself; 2026-12-14 improve.py still ran (no stamp yet, and the
        # switch-off was only a very long interval) and filed gradrix/gflo#3, which the loop then built
        (self.fake / 'ledger').touch()
        self.run_loop()
        self.assertNotIn('improve.py', self.rig_log())

    def test_self_improvement_starts_once_a_ledger_exists_and_then_rests(self):
        self.improve_every = '21600'
        self.run_loop()
        self.assertNotIn('improve.py', self.rig_log())  # no finished builds yet: nothing to learn from
        (self.fake / 'ledger').touch()
        (self.fake / 'leased').touch()
        (self.fake / 'improving').touch()  # the last run still waits for the GPU: no second one behind it
        self.run_loop()
        self.assertNotIn('improve.py run', self.rig_log())
        (self.fake / 'improving').unlink()
        self.run_loop()
        starts = [l for l in self.rig_log().splitlines() if 'improve.py' in l]
        self.assertEqual(len(starts), 1)
        self.assertIn('gpu-lease run --name factory-improve --class batch -- python3 ops/factory/improve.py run', starts[0])
        self.run_loop()
        self.assertEqual(len([l for l in self.rig_log().splitlines() if 'improve.py' in l]), 1)  # rests until the stamp ages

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

    def test_a_thread_larger_than_one_argument_is_still_read(self):
        # 2026-12-14: control-plane#1's comments passed 128 KiB, the most one argument may hold, and the loop logged
        # "could not read its thread" every round
        long = 'x' * 4000
        thread = []
        for i in range(30):
            thread += [{'user': {'login': 'owner'}, 'body': f'q{i} {long}'},
                       {'user': {'login': 'factory'}, 'body': f'<!-- gflo:reply -->\na {long}'}]
        self.issue(5, 'RAM?', 'How much?', ['factory', 'question'], thread=thread + [{'user': {'login': 'owner'}, 'body': 'last'}])
        self.assertEqual(self.kinds(self.run_loop(), 5), ['ack', 'reply'])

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
