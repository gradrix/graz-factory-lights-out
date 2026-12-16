"""One change request from a Forgejo issue to a pull request (unit 23c), run on the rig by the issue loop.

  request.py run --repo OWNER/NAME --issue N --title TITLE --request FILE --out DIR --config CONFIG [--state DIR]
                 [--environment-store DIR] [--api URL] [--token-file FILE]

1. Clones the repository's main as the `factory` account (token file, sent as a header, never in a URL or argument),
   empties whole-file Ansible vaults in a local-only commit (models never see them, as for questions).
2. Runs the request engine (ops/factory/engine.py) on that clone: intent, plan, steps, final acceptance.
3. Delivered: replays the step commits onto the real main (the vault commit stays behind), pushes branch
   gflo/issue-N-RUN and opens a pull request as `factory` (main is protected: the owner reviews and merges).

DIR/status.json says where it is: {"phase": cloning|engine|pushing|done|failed, "pr": url, "branch", "error"}.
The engine's own record is DIR/engine/record.json. Rerunning the same command continues.
"""
import argparse
import fcntl
import http.client
import json
import re
import shutil
import time
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import engine  # noqa: E402
from gflo import checkpoint
from gflo.hosted import client_for  # noqa: E402
import experience  # noqa: E402
from gflo.prepare import manifest_names  # noqa: E402

VAULT_MESSAGE = 'gflo: vault files emptied for the model (local only, never pushed)'
START_MESSAGE = 'Start a Python project (GFLO factory: the repository had none to build and test the change in)'
LEDGER = '~/factory/ledger.jsonl'  # one line per finished run (remember)


def auth(token):
    """The token as git config from the environment: never in a URL or an argument (ps shows those to every user)."""
    return {**os.environ, 'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.extraHeader',
            'GIT_CONFIG_VALUE_0': f'Authorization: token {token}'} if token else None


def git(repo, *args, token=None):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True,
                          env=auth(token)).stdout.strip()


def ident(repo):
    for key, value in (('user.name', 'factory'), ('user.email', 'factory@gflo.local')):
        git(repo, 'config', key, value)


def status(out, **fields):
    path = Path(out) / 'status.json'
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(fields)
    if fields:
        checkpoint.save(path, data)
    return data


def prepare(url, out, token):
    """OUT/repo: main of URL with a local commit emptying vault files on top (never pushed), then, for a repository
    with no project yet, a commit starting a Python project (pushed with the change: the change queue builds and tests
    steps only in a project it can set up). Returns (base sha, model head: the last local-only commit)."""
    repo, mark = Path(out) / 'repo', Path(out) / 'model_head'
    if repo.exists() and not mark.exists():  # interrupted before it was ready (QA F4): start it again
        shutil.rmtree(repo)
    if not (repo / '.git').exists():
        subprocess.run(['git', 'clone', '-q', '--branch', 'main', url, str(repo)], check=True, capture_output=True,
                       text=True, env=auth(token))
        ident(repo)
        vaults = [p for p in git(repo, 'ls-files').splitlines()
                  if (repo / p).is_file() and (repo / p).read_bytes()[:15] == b'$ANSIBLE_VAULT;']
        for path in vaults:
            (repo / path).write_bytes(b'')
        if vaults:
            git(repo, 'commit', '-qam', VAULT_MESSAGE)
        model_head = git(repo, 'rev-parse', 'HEAD')  # the last local-only commit; the start commit after it is pushed
        if not manifest_names(repo):
            start_project(repo, url.rstrip('/').removesuffix('.git').rsplit('/', 1)[-1])
        (Path(out) / 'carried.json').write_text(json.dumps(carry(out, repo)) + '\n')
        mark.write_text(model_head + '\n')  # ready: written last
    return git(repo, 'rev-parse', 'origin/main'), mark.read_text().strip()


def carry(out, repo):
    """Put the accepted work of this request's latest earlier run on top of OUT/repo (owner 2026-12-13: a new attempt
    rebuilt from nothing what earlier ones had accepted; control-plane#1 ran 25 times). Replays that run's step commits
    (its model head to the head of its last integration clone) with cherry-pick; any conflict, and nothing is carried.
    Returns [{run, steps: [subject]}] (empty when nothing was carried); OUT/carried.json keeps it for a resumed run."""
    out, repo = Path(out), Path(repo)
    runs = sorted((p for p in out.parent.iterdir() if p.is_dir() and p.name.isdigit() and int(p.name) < int(out.name)),
                  key=lambda p: int(p.name), reverse=True) if out.parent.is_dir() and out.name.isdigit() else []
    start = git(repo, 'rev-parse', 'HEAD')
    for run in runs:
        try:
            record = json.loads((run / 'engine' / 'record.json').read_text())
            head = (run / 'model_head').read_text().strip()
        except (OSError, ValueError):
            continue
        # the latest round's clone holds every accepted step (a run that stopped in a repair round never recorded its
        # integration clone; carrying the first round's lost 5 of 8 accepted steps, control-plane#1, 2026-12-13)
        rounds = sorted((q.parent for q in (run / 'engine').glob('queue*/queue.json') if (q.parent / 'integration' / '.git').exists()),
                        key=lambda q: (q / 'queue.json').stat().st_mtime)
        clone = Path(record.get('integration') or (rounds[-1] / 'integration' if rounds else run / 'engine' / 'queue' / 'integration'))
        if not (clone / '.git').exists():
            continue
        try:
            git(repo, 'fetch', '-q', str(clone), '+gflo/queue:refs/gflo/carry')
            commits = git(repo, 'rev-list', '--reverse', '--no-merges', f'{head}..refs/gflo/carry').split()
        except subprocess.CalledProcessError:
            continue
        kept = []
        for commit in commits:
            subject = git(repo, 'log', '-1', '--format=%s', commit)
            if subject in (START_MESSAGE, VAULT_MESSAGE):
                continue  # this clone has its own
            try:
                git(repo, 'cherry-pick', '--allow-empty', commit)
            except subprocess.CalledProcessError:
                subprocess.run(['git', '-C', str(repo), 'cherry-pick', '--abort'], capture_output=True)
                git(repo, 'reset', '-q', '--hard', start)
                return []
            kept.append(subject)
        if kept:
            return [{'run': run.name, 'steps': kept}]
    return []


def start_project(repo, name):
    """The smallest Python project the change queue can prepare and test: a manifest and one passing test."""
    slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'project'
    (repo / 'pyproject.toml').write_text(f'[project]\nname = "{slug}"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                                         'dependencies = []\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (repo / 'tests').mkdir(exist_ok=True)
    (repo / 'tests' / 'test_project.py').write_text(
        '"""Started by the GFLO factory: the steps of this change add their own tests next to this one."""\n\n\n'
        'def test_the_project_starts():\n    assert True\n')
    git(repo, 'add', 'pyproject.toml', 'tests/test_project.py')
    git(repo, 'commit', '-qm', START_MESSAGE)


def prepare_branch(out, base, model_head, branch, clone=None):
    """Replay the engine's step commits (model_head..gflo/queue of its last integration clone: after repairs, the last
    round's) onto BASE on BRANCH."""
    repo, clone = Path(out) / 'repo', Path(clone or Path(out) / 'engine' / 'queue' / 'integration')
    git(repo, 'fetch', '-q', str(clone), f'gflo/queue:refs/gflo/steps')
    commits = git(repo, 'rev-list', '--reverse', f'{model_head}..refs/gflo/steps').split()
    if not commits:
        raise RuntimeError('the engine delivered no commits')
    git(repo, 'checkout', '-q', '-B', branch, base)
    for commit in commits:
        git(repo, 'cherry-pick', '--allow-empty', commit)
    if git(repo, 'diff', '--name-only', base, branch) == '':
        raise RuntimeError('the replayed change is empty')
    return git(repo, 'rev-parse', branch)


def open_pr(api, token, repo, issue, title, branch, body, opener=None):
    request = urllib.request.Request(f'{api}/repos/{repo}/pulls', method='POST', data=json.dumps(
        {'title': f'{issue}: {title}', 'head': branch, 'base': 'main', 'body': body}).encode(),
        headers={'Authorization': f'token {token}', 'Content-Type': 'application/json'})
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    with opener(request, timeout=60) as response:
        return json.load(response)


def pr_body(issue, out):  # ISSUE: where it was asked, #N or OWNER/REPO#N
    record = json.loads((Path(out) / 'engine' / 'record.json').read_text())
    final = record.get('final') or {}
    lines = [f'For {issue}. {final.get("summary", "")}'.strip(), '', '**What was asked:** ' + (record.get('intent') or {}).get('objective', ''), '',
             '**Checked against:**'] + [f'- {"✅" if c["met"] else "❌"} {c.get("criterion", "")}' for c in final.get('criteria', [])]
    if record.get('follow_ups'):  # problems the final check noticed beyond the criteria (ops/factory/loop.py)
        lines += ['', '**Noticed, not fixed here (follow-ups):**'] + [f'- {f}' for f in record['follow_ups']]
    lines += ['', '**Steps:**'] + [f'{i}. {s["objective"]}' for i, s in enumerate((record.get('plan') or {}).get('steps', []), 1)]
    if record.get('progressive'):
        how = ('Built by the GFLO factory with Pi. The atom queue checked the change against frozen tests '
               'and the project suite. QA reviewed the result against the request.')
    elif record.get('loop') == 'atoms':
        how = ('Built by the GFLO factory\'s atom loop: the planner specified each step as a failing test, the local '
               'model made it pass with no new failures in the suite, and QA checked the whole change.')
    else:
        kinds = {profile.get('kind') for profile in record.get('profiles', {}).values()}
        mode = 'frontier-only' if kinds == {'hosted'} else 'hybrid' if 'hosted' in kinds else 'local'
        how = (f'Built by the GFLO factory in {mode} mode; each step passed the repository\'s tests (no new failures) '
               'and a review.')
    lines += ['', how + ' Release requires the trusted controller checks. Close to reject and explain why in the issue.']
    return '\n'.join(lines)


def zone_search(query, run=subprocess.run):
    """A web search for a repair, through the research zone (ops/zones: SearXNG and the egress proxy on the isolated
    gflo-research network): the results and the text of the top page. None when the zone is not up."""
    def tool(*argv):
        done = run(['docker', 'run', '--rm', '--network', 'gflo-research', 'gflo-webtool', *argv],
                   capture_output=True, text=True, timeout=150)
        return (done.stdout or done.stderr).strip()
    results = tool('search', query, '--n', '5')
    top = next((line.strip() for line in results.splitlines() if line.strip().startswith(('http://', 'https://'))), None)
    return results + ('\n\nTop page:\n' + tool('fetch', top, '--limit', '5000') if top else '')


def zone_up(run=subprocess.run):
    try:
        return run(['docker', 'network', 'inspect', 'gflo-research'], capture_output=True).returncode == 0
    except OSError:  # no docker here
        return False


def earlier_attempts(out, limit=4):
    """The latest LIMIT earlier runs of the same request (sibling run directories of OUT), each as what was tried and how
    it failed: the next attempt is told not to repeat them (owner 2026-12-11: retry with different tries, keeping what
    was tried and how it failed)."""
    out, attempts = Path(out), []
    if not out.parent.is_dir():
        return attempts
    runs = sorted((p for p in out.parent.iterdir() if p.is_dir() and p.name.isdigit() and p != out), key=lambda p: int(p.name))
    for run in runs[-limit:]:
        def read(*parts):
            try:
                return json.loads(run.joinpath(*parts).read_text())
            except (OSError, ValueError):
                return {}
        record, state, deploy = read('engine', 'record.json'), read('status.json'), read('deploy', 'status.json')
        checks = (run / 'checks.txt').read_text(errors='replace')[-1500:] if (run / 'checks.txt').is_file() else None
        if not record and not state:
            continue
        final, outcome = record.get('final') or {}, record.get('outcome') or {}
        failed = {k: v.get('acceptance') or v.get('status') for k, v in ((record.get('steps') or {}).get('done') or {}).items()
                  if not v.get('commit')}
        attempt = {'run': run.name, 'outcome': state.get('outcome') or record.get('status') or state.get('phase'),
                   'plan': [s['objective'][:300] for s in (record.get('plan') or {}).get('steps', []) if s.get('id') != engine.E2E_ID],
                   'repairs': [r.get('diagnosis') for r in record.get('repairs', [])],
                   'failed_steps': failed, 'stopped_at': outcome.get('stopped_at'),
                   # the atom loop's evidence for where it stopped: the failing tests, not only a step name
                   'evidence': {k: str(v)[-1500:] for k, v in (outcome.get('evidence') or {}).items()
                                if k in ('atom', 'checks', 'deploy_manifest', 'final_check', 'unmet')} or None,
                   'unmet': [f"{c.get('criterion')}: {c.get('evidence')}" for c in final.get('criteria', []) if not c.get('met')],
                   'error': state.get('error'), 'pull_request': state.get('pr'),
                   'deploy': (deploy.get('error') or deploy.get('phase') or '')[-800:] or None, 'checks': checks}
        attempts.append({k: v for k, v in attempt.items() if v})
    return attempts


def remember(ledger, args, out, result):
    """One line per finished run in LEDGER (the factory's memory across runs: what failed and why, what repairs found),
    read by ops/factory/improve.py to propose fixes to the factory itself."""
    path = Path(out) / 'engine' / 'record.json'
    record = json.loads(path.read_text()) if path.exists() else {}
    steps = (record.get('steps') or {}).get('done', {})
    entry = {'at': round(time.time()), 'repo': args.repo, 'issue': str(args.issue), 'run': str(out),
             'objective': (record.get('intent') or {}).get('objective', ''),
             'plan': [s.get('objective', '')[:1000] for s in (record.get('plan') or {}).get('steps', [])],
             'outcome': result.get('outcome') or result.get('phase'), 'error': result.get('error'),
             'failed_steps': {k: {f: v.get(f) for f in ('status', 'detail', 'acceptance') if v.get(f)}
                              for k, v in steps.items() if not v.get('commit')},
             'repairs': [{k: r.get(k) for k in ('failed_step', 'diagnosis', 'action')} for r in record.get('repairs', [])],
             'unmet': [c.get('criterion') for c in (record.get('final') or {}).get('criteria', []) if not c.get('met')],
             'question': (record.get('outcome') or {}).get('question')}
    entry['failure_attribution'] = experience.classify(entry)
    Path(ledger).expanduser().parent.mkdir(parents=True, exist_ok=True)
    with Path(ledger).expanduser().open('a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        terminated = True
        for line in f:
            terminated = line.endswith('\n')
            try:
                old = json.loads(line)
            except ValueError:
                continue
            if (isinstance(old,dict) and old.get('run') == entry['run']
                    and old.get('outcome') == entry['outcome']):
                return
        f.write(('' if terminated else '\n') + json.dumps(entry) + '\n')
        f.flush()
        os.fsync(f.fileno())


RUNTIME_DIR = Path('~/.config/gflo/runtime').expanduser()  # owner grants, the same ones serve.py applies in production
PLAIN = re.compile(r'.*(_URL|_PATH|_REPOS|_USER|_SECONDS|_DIR|_HOST)|(HTTPS?|NO)_PROXY')  # settings, not secrets


def shape(value, depth=0):
    """A JSON value's structure without its data: key names and types (first items of lists)."""
    if isinstance(value, dict) and depth < 5:
        return {key: shape(item, depth + 1) for key, item in list(value.items())[:25]}
    if isinstance(value, list) and depth < 5:
        items = [item for item in value[:3]]
        merged = {}
        for item in items:
            if isinstance(item, dict):
                merged.update(shape(item, depth + 1))
        return [merged] if merged else [shape(items[0], depth + 1)] if items else []
    return "null" if value is None else type(value).__name__


def protected_env(repo, directory=None):
    """The environment keys the owner's runtime grant sets for REPO's service (none without a valid grant)."""
    from ops.apps import runtime as service_runtime
    try:
        grant = service_runtime.load(Path(directory or RUNTIME_DIR) / (repo.replace('/', '-') + '.json'), repo)
    except (OSError, ValueError):
        return []
    return list((grant or {}).get('protected_env') or [])


def runtime_contract(repo, directory=None):
    """What the deployed service receives from the owner's runtime grant (ops/apps/runtime.py): environment settings
    (values only for plain settings such as URLs and paths, secret names only), read-only files and their JSON shape,
    and the isolated network. Empty when the repository has no grant. 2026-12-12: control-plane went live built
    against settings nobody had told it about, and showed nothing."""
    from ops.apps import runtime as service_runtime
    try:
        grant = service_runtime.load(Path(directory or RUNTIME_DIR) / (repo.replace('/', '-') + '.json'), repo)
    except (OSError, ValueError):
        return ''
    if not grant:
        return ''
    lines = ['Production runtime (from the owner\'s runtime grant; the deployed service receives exactly this, staging and '
             'tests do not, so read these settings at startup and degrade clearly when one is missing; never set them '
             'in deploy.json "env", the deploy refuses that):']
    if grant.get('env_file'):
        lines.append('- Environment variables:')
        for line in Path(grant['env_file']).read_text().splitlines():
            key, _, value = line.partition('=')
            if not line.strip() or line.startswith('#'):
                continue
            lines.append(f'  - {key}={value}' if PLAIN.fullmatch(key) else
                         f'  - {key}: a secret, set at runtime; send it only to the service it is for, never log or show it')
    for mount in grant.get('mounts', []):
        source = Path(mount['source'])
        files = sorted(source.iterdir())[:10] if source.is_dir() else [source]
        for file in files:
            target = mount['target'] + ('/' + file.name if source.is_dir() else '')
            if file.suffix == '.json':
                try:
                    lines.append(f'- Read-only file {target}, JSON shaped like: {json.dumps(shape(json.loads(file.read_text())))[:3000]}')
                    continue
                except (OSError, ValueError):
                    pass
            lines.append(f'- Read-only file {target}')
    lines.append(f'- Network: isolated ({grant["network"]}); outbound only through the configured HTTP(S)_PROXY to the '
                 'services named above; the mesh reaches the app through a forwarder on its declared port.')
    return '\n'.join(lines)


def confirmed_pr(row, state):
    head, base = row.get('head') or {}, row.get('base') or {}
    if (row.get('state') == 'open' and head.get('ref') == state['branch']
            and head.get('sha') == state['head'] and base.get('ref') == 'main'
            and all((side.get('repo') or {}).get('full_name') == state['target'] for side in (base, head))):
        return row.get('html_url')


def reconcile(args, state, opener):
    """Only an open PR for our exact published branch and SHA can finish a lost POST."""
    endpoint = f'{args.api}/repos/{args.repo}/pulls'
    token = Path(args.token_file).expanduser().read_text().strip()
    read = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    for page in range(1, 6):
        query = urllib.request.Request(f'{endpoint}?state=open&limit=50&page={page}',
                                       headers={'Authorization': f'token {token}'})
        with read(query, timeout=15) as response:
            rows = json.load(response)
        if not rows:
            break
        for row in rows:
            pr = confirmed_pr(row,state)
            if pr:
                return pr
    return None


def publish(args, state, url, token, opener):
    out = Path(args.out)
    branch, head = state['branch'], state['head']
    if state['target'] != args.repo or branch != f'gflo/issue-{args.issue}-{out.name}':
        raise ValueError('publication target changed')
    if state['phase'] == 'publishing':
        ref = f'refs/heads/{branch}'
        remote = git(out/'repo', 'ls-remote', '--heads', url, ref, token=token)
        if not remote:
            git(out/'repo', 'push', '-q', url, f'{head}:{ref}', token=token)
        elif remote.split()[0] != head:
            raise ValueError('remote branch changed')
        # After this durable boundary only read-only reconciliation is allowed.
        state = status(out, phase='reconciling', error='Check the pull request for this branch before retrying.')
        thread = getattr(args, 'thread', None)
        asked = f'#{args.issue}' if not thread or thread == f'{args.repo}#{args.issue}' else thread
        try:
            response = open_pr(args.api, token, args.repo, asked, args.title, branch, pr_body(asked, out), opener)
            pr = confirmed_pr(response,state)
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            pr = reconcile(args, state, opener)
    else:
        pr = reconcile(args, state, opener)
    if not pr:
        return state
    return status(out, phase='done', outcome='delivered', pr=pr, error=None)


def run(args, *, run_request=None, opener=None):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out/'.request.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run_locked(args, run_request, opener)


def run_locked(args, run_request, opener):
    result = build(args, run_request=run_request, opener=opener)
    if result.get('phase') in ('done', 'failed') and not result.get('remembered'):
        remember(getattr(args, 'ledger', None) or LEDGER, args, args.out, result)
        result = status(args.out, remembered=True)
    return result


def build(args, *, run_request=None, opener=None):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    token = Path(args.token_file).expanduser().read_text().strip()
    url = getattr(args, 'remote', None) or f'{args.api.removesuffix("/api/v1")}/{args.repo}.git'
    branch = f'gflo/issue-{args.issue}-{out.name}'
    state = status(out)
    if state.get('phase') == 'done':
        return state
    try:
        if state.get('phase') in ('publishing', 'reconciling'):
            return publish(args, state, url, token, opener)
        status(out, phase='cloning', remembered=False, error=None)
        base, model_head = prepare(url, out, token)
        status(out, phase='engine', base=base)
        config = json.loads(Path(args.config).read_text())
        # Timestamp attempts of one issue share a controller-owned ledger.
        config['budget_file'] = str(Path(config.get('budget_file', out.parent / 'request-budget.json')).resolve())
        config['protected_env'] = protected_env(args.repo, getattr(args, 'runtime_directory', None))
        carried = json.loads((out / 'carried.json').read_text()) if (out / 'carried.json').exists() else []
        if carried:  # the change is shown from before the carried work: it is part of what this run delivers
            config['change_base'] = model_head
            config['carried'] = carried
        text = Path(args.request).read_text()
        recorded = out / 'engine' / 'record.json'
        if recorded.exists() and 'request' in json.loads(recorded.read_text()):
            text = json.loads(recorded.read_text())['request']  # a resumed run keeps the request it started with
        else:
            contract = runtime_contract(args.repo, getattr(args, 'runtime_directory', None))
            text = text + ('\n\n' + contract if contract else '')
        if run_request is None and config.get('loop') == 'atoms':  # product decision 009: the atom loop
            import functools
            import loop
            run_request = functools.partial(loop.run, progressive=True, environment_store=args.environment_store)
        record = (run_request or engine.run_request)(
            text, out / 'repo', out / 'engine', config=config,
            registry=json.loads(engine.REGISTRY.read_text()),
            client_for=client_for,
            run_steps=engine.queue_runner(getattr(args, 'state', None) or str(out / 'state'), args.environment_store), add_dependencies=True,
            earlier=earlier_attempts(out), plan=json.loads(Path(args.plan).read_text()) if getattr(args, 'plan', None) else None,
            web=zone_search if zone_up() else None,
            examples=experience.successful(getattr(args, 'ledger', None) or LEDGER,
                                           query=Path(args.request).read_text(), repo=args.repo))
        if record['status'] != 'delivered':
            return status(out, phase='done', outcome=record['status'], error=None)
        if config.get('specialists') and config.get('loop') == 'atoms':
            import team
            verdict = team.release_check(record, git(record['integration'], 'rev-parse', 'HEAD'))
            status(out, phase='release_check', integration_test=verdict)
        head = prepare_branch(out, base, model_head, branch, record.get('integration'))
        state = status(out, phase='publishing', target=args.repo, branch=branch, head=head,
                       verification_version=(record.get('verification') or {}).get('version', 0))
        return publish(args, state, url, token, opener)
    except Exception as error:  # recorded for the issue loop; never the token (git and the API do not echo it)
        if status(out).get('phase') in ('publishing','reconciling'):
            return status(out, error='Publication uncertain. Check the remote branch and pull request.')
        detail = getattr(error, 'stderr', '') or str(error)
        return status(out, phase='failed', remembered=False, error=f'{type(error).__name__}: {detail}'[-800:])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    r = sub.add_parser('run')
    for name in ('--repo', '--issue', '--title', '--request', '--out', '--config'):
        r.add_argument(name, required=True)
    r.add_argument('--state', help='queue state directory; default OUT/state: one per build, since a state directory takes one run at a time '
                   '(control-plane#1, 2026-12-11: a second build running at the same time found the shared one locked)')
    r.add_argument('--environment-store', default=str(Path.home() / 'gflo-bench' / 'envs'))
    r.add_argument('--api', default='https://git.ts.vpn.lmgx.site/api/v1')
    r.add_argument('--token-file', default='~/.local/state/forgejo/factory-token')
    r.add_argument('--thread', help='OWNER/REPO#N where it was asked, when that is another repository (a new project)')
    r.add_argument('--ledger', default=LEDGER, help='where finished runs are remembered')
    r.add_argument('--plan', help='a plan made elsewhere (the hybrid master, ops/factory/master_plan.sh), used if it passes the checks')
    e = sub.add_parser('earlier', help='print the earlier attempts a new run in OUT would be shown (JSON)')
    e.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    if args.command == 'earlier':
        print(json.dumps(earlier_attempts(args.out)))
        return 0
    result = run(args)
    print(json.dumps(result))
    return 0 if result.get('phase') == 'done' else 1


if __name__ == '__main__':
    sys.exit(main())
