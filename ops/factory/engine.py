"""Request → steps engine (unit 26b, product decision 006): turns one plain-language request into a delivered change.

  engine.py run REQUEST_FILE --repo REPO --out OUT --config CONFIG [--environment-store DIR] [--state DIR]
  engine.py show OUT

Stages, each recorded in OUT/record.json (and appended to OUT/events.jsonl) before the next starts, so a rerun of the
same command continues where it stopped and `show` replays what happened:

1. intent (role slot `intent`): the request becomes an objective, acceptance criteria and out-of-scope notes, or one
   question for the owner when the request cannot be built without an answer (the run stops: `needs owner`).
2. plan (slot `planner`): ordered small steps, each a self-contained change objective (at most MAX_STEPS).
3. steps (slot `coder`, its reviewer the `qa` slot): the change queue (gflo/queue.py) builds each step on an
   integration branch in a controller-owned clone with `gflo task init` acceptance (no new test failures) and review;
   a step that ends without acceptance stops the queue, and nothing later is integrated.
3b. repair (slot `planner`, at most MAX_REPAIRS rounds): a stopped round's evidence (failed step, its result and
   acceptance message, the end of its log, the accepted steps) gets a diagnosis and an action: retry or replan the
   remaining steps (new step ids, packages may be declared) as a new queue round on top of the accepted work
   (OUT/queue-rN), or ask the owner one question.
4. final acceptance (slot `qa`): the whole feature patch is checked against the intent's acceptance criteria.

Outcome (`record.json` "status"): delivered, rejected (final acceptance failed), stopped (a step failed after the
repairs), needs owner. The source repository is only read, except that --add-dependencies commits the plan's packages
to its manifest (refused when the manifest has uncommitted edits); the result is branch gflo/queue of the last round's
integration clone (record "integration"), the whole change since record "base".
Role slots and modes: ops/factory/modes.py (unit 26a). A hosted master (hybrid mode) arrives with unit 26d.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import modes  # noqa: E402


def deploy_problem(root, protected=()):
    """Why the deploy would refuse ROOT's deploy.json (None when there is none or it is fine): the same check ops/apps/serve.py
    runs before building, so a manifest the deploy refuses never leaves the factory (control-plane#1 sent its health
    path as an object, and listened on 127.0.0.1)."""
    if not (Path(root) / 'deploy.json').is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location('gflo_apps_serve', HERE.parent / 'apps' / 'serve.py')
    serve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve)
    try:
        spec = serve.manifest(root, 'service')
    except serve.ServeError as error:
        return str(error)
    # the owner's runtime grant sets these (config protected_env, from ops/factory/request.py); serve.py refuses a
    # manifest that sets them too (2026-12-13: control-plane#1 was delivered with CATALOG_PATH in deploy.json and its
    # deploy was refused)
    clash = sorted(set(spec.get('env') or {}) & set(protected or ()))
    if clash:
        return ('deploy.json cannot override an owner-supplied runtime setting: ' + ', '.join(clash) +
                ' (the owner\'s runtime grant sets them in production; remove them from deploy.json "env" and read them '
                'from the environment)')
    # the repository's CI runs the same tests with its workflow's env: a workflow that pins a setting to loopback starts
    # the app where its end-to-end test cannot reach it (control-plane PR 12, 2026-12-13: CONTROL_PLANE_HOST=127.0.0.1 for
    # every step; every end-to-end test failed in CI with "server never became healthy" after passing in the factory)
    setting = re.compile(r'^\s+([A-Z][A-Z0-9_]*)\s*:\s*["\']?([^"\'\s#]+)["\']?\s*(#.*)?$')
    for folder in ('.forgejo/workflows', '.github/workflows'):
        for workflow in sorted((Path(root) / folder).glob('*.y*ml')):
            for line in workflow.read_text(errors='replace').splitlines():
                found = setting.match(line)
                if found and serve.LOOPBACK.fullmatch(found.group(2)):
                    return (f'{folder}/{workflow.name} sets {found.group(1)}={found.group(2)} for its steps: the service must '
                            'listen on 0.0.0.0 (deploy.json), and the end-to-end test, started with the inherited environment, '
                            'cannot reach it in CI; remove that setting or set it to 0.0.0.0')
    return None

REGISTRY = HERE.parents[1] / 'ops' / 'models' / 'registry.json'
MAX_STEPS = 6
MAX_DEPENDENCIES = 8
START_TOKENS, MAX_TOKENS = 8192, 32768  # answer budget per model call (reasoning included), doubled when cut off
PATCH_LIMIT = 60000  # at least this many characters of the change shown to the final check (more with the model's context)

INTENT = """You turn an owner's request for a change to a software repository into a precise brief. Answer with one
JSON object: {"objective": one paragraph saying what must be true when done, "acceptance": a list of 1-6 observable,
checkable criteria, "out_of_scope": a list (may be empty), "question": null, or one short question for the owner when
the request cannot be built correctly without their answer (then the other fields may be empty)}. Do not invent
requirements the request does not imply; prefer null over a question when a reasonable default exists."""

PLAN = """You split a change into small ordered steps for a coding model that sees one step at a time on top of the
previous steps' accepted work. Answer with one JSON object: {"steps": [{"id": short-name, "objective": a
self-contained instruction for that step, naming files or functions when known}], "dependencies": [PyPI requirement strings]}. Use 1 to %d steps; each step must
leave the test suite passing and should change only a few files. Order them so each builds on the ones before.
Steps cannot change dependency manifests (pyproject.toml, requirements*.txt): list in "dependencies" every third-party
package the whole change needs that the project does not declare yet (at most %d; [] when none; prefer the standard
library); they are added before the first step. A last step that adds an end-to-end test running the program as its
user would is appended automatically: do not plan one.""" % (MAX_STEPS, MAX_DEPENDENCIES)
PLAN_AGAIN = """

"earlier_attempts" lists earlier attempts at this same request and how each failed (plan, repairs, failed steps,
unmet criteria, deploy errors). Do not repeat an approach that failed: find the cause in their evidence and plan
around it, and add "different": one or two sentences on what this plan does differently and why that avoids the
earlier failures."""

PLAN_KEPT = """

"already_done" lists steps an earlier attempt finished and that are already in the code you see (kept so they are not
rebuilt): plan only the work that remains, building on them; change them only where the earlier attempts' evidence
shows they are wrong."""


def same_plan(objectives):
    return {re.sub(r'\s+', ' ', o.lower()).strip()[:300] for o in objectives}


def check_different(answer, earlier):
    """With EARLIER attempts, a plan must say how it differs and must not be one of theirs again."""
    if not earlier:
        return None
    if not str(answer.get('different', '')).strip():
        return '"different" must say what this plan does differently from the earlier attempts'
    mine = same_plan(s.get('objective', '') for s in answer.get('steps', []) if s.get('id') != E2E_ID)
    for attempt in earlier:
        if attempt.get('plan') and same_plan(attempt['plan']) == mine:
            return (f'this plan repeats attempt {attempt.get("run")}, which ended {attempt.get("outcome")}: '
                    'choose a different approach')
    return None

FINAL = """You check a finished change against the acceptance criteria it was built for. You get the objective, the
criteria and the full patch (file by file; "omitted_files" names files too large to show). Answer with one JSON object: {"criteria": [{"id": the supplied acceptance id, "criterion": the exact supplied criterion text, "met": true or false,
"evidence": file and line in the patch, or why it is missing, at most two sentences}], "decision": "accept" when every criterion is met, else
"reject", "summary": two sentences for the owner in plain words}. Return exactly one result for every supplied id, including unmet criteria; evidence must not be empty. The patch includes an end-to-end test that runs the
program as its user would; it passed. Criteria a running program shows are judged by that test: met only when it
exercises them. Criteria that need systems absent here (live data, CI runs, a deployed address) are judged by the code
that implements them, with the evidence naming what to check after merging. A criterion that depends only on
files in "omitted_files" is not met: say "omitted" in its evidence. Also read the original request: reject when the
intent omitted a material requested behavior, explaining that omission in the summary and relevant evidence."""


class EngineError(RuntimeError):
    pass


def ask_json(client, config, system, payload, check, phase, *, schema=None):
    """One JSON answer from the role's model; one corrective retry when it is malformed or fails CHECK. An answer cut
    off at the token budget (reasoning counts against it) is asked again with the budget doubled, up to MAX_TOKENS
    (control-plane#1: the final check's answer stopped mid-JSON at 4,096 tokens)."""
    from gflo.worker import skill_prompt
    from gflo.reasoning import default_effort
    messages = [{'role': 'system', 'content': system + skill_prompt(config)}, {'role': 'user', 'content': payload}]
    # Large local planning and independent test generation often spend the first 8k on reasoning.
    initial = MAX_TOKENS if config.get('specialists') and phase in ('atom plan', 'integration design', 'final acceptance') else START_TOKENS
    problem, tokens, corrections = None, initial, 0
    while True:
        body = {'model': config['model'], 'messages': messages, 'temperature': 0, 'max_tokens': tokens,
                'reasoning_effort': config.get('reasoning', default_effort(config['model'])), 'response_format': {'type': 'json_object'}}
        if schema is not None:
            body['response_format'] = dict(type='json_schema',json_schema=dict(
                name='factory_answer',strict=True,schema=schema))
        if config.get('use_server_context'):
            client.fit_context(body)
        if config.get('specialists') and config.get('thinking_budget') and not config['model'].startswith('codex:'):
            cap = min(config['thinking_budget'], body['max_tokens'] * 3 // 4)
            body.update(thinking_token_budget=cap, thinking_budget_tokens=cap)
        choice = client.request('/v1/chat/completions', body, timeout=1800)['choices'][0]
        content = choice['message'].get('content') or ''
        if choice.get('finish_reason') == 'length':
            if config.get('use_server_context'):
                raise EngineError(f'{phase}: exhausted the remaining model context')
            if tokens >= MAX_TOKENS:
                raise EngineError(f'{phase}: the answer did not fit in {MAX_TOKENS} tokens')
            tokens *= 2
            continue
        try:
            answer = json.loads(content)
            problem = check(answer)
        except ValueError as error:
            problem = f'not JSON ({error})'
        if not problem:
            return answer
        if corrections == 1:
            raise EngineError(f'{phase}: the model gave no usable answer ({problem})')
        corrections += 1
        messages = messages + [{'role': 'assistant', 'content': content[:4000]},
                               {'role': 'user', 'content': f'Your answer was not usable: {problem}. Answer again with the JSON object only.'}]


def check_intent(answer):
    if not isinstance(answer, dict):
        return 'not an object'
    if answer.get('question'):
        return None if isinstance(answer['question'], str) else 'question must be text or null'
    if not str(answer.get('objective') or '').strip():
        return 'objective is empty'
    criteria = answer.get('acceptance')
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 6 or not all(isinstance(c, str) and c.strip() for c in criteria):
        return 'acceptance must be a list of 1-6 non-empty strings'
    return None


def check_plan(answer):
    steps = answer.get('steps') if isinstance(answer, dict) else None
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        return f'steps must be a list of 1-{MAX_STEPS} items'
    ids = [str(s.get('id', '')) if isinstance(s, dict) else '' for s in steps]
    if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,40}', i) for i in ids) or len(set(ids)) != len(ids):
        return 'step ids must be unique short names (letters, digits, . _ -)'
    if any(i.startswith(E2E_ID) for i in ids):
        return 'end-to-end step ids are reserved for the controller; plan only implementation steps'
    if not all(str(s.get('objective', '')).strip() for s in steps):
        return 'every step needs an objective'
    dependencies = answer.get('dependencies', [])
    if not isinstance(dependencies, list) or len(dependencies) > MAX_DEPENDENCIES or not all(
            isinstance(d, str) and REQUIREMENT.fullmatch(d.strip()) for d in dependencies):
        return f'dependencies must be a list of at most {MAX_DEPENDENCIES} PyPI requirement strings such as "flask>=3"'
    return None


REQUIREMENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,60}(\[[A-Za-z0-9,._-]{1,60}\])?'
                         r'( ?(==|>=|<=|~=|!=|<|>) ?[A-Za-z0-9.*+!_-]{1,30}( ?, ?(==|>=|<=|~=|!=|<|>) ?[A-Za-z0-9.*+!_-]{1,30})*)?')
FIXED = ('Dependency manifests (pyproject.toml, requirements*.txt) are fixed during this step: do not edit them. '
         'Third-party packages available: {}.')


E2E_ID = 'end-to-end'
E2E = ('Add or extend an end-to-end test (tests/test_end_to_end.py) that uses the change the way its user would: start '
       'the program exactly as the README or the entry point documents it (a real process: server, command line or '
       'script), with no backing systems available unless the project documents fakes for them, and exercise every '
       'acceptance criterion that a running program can show (for a web app: request every page and API route and '
       'require no server error). Do not mock or patch the project\'s own code. When the test finds a failure, fix the '
       'code, not the test. When the program is a long-running service (a web app or API), also add deploy.json at the '
       'top of the repository, {{"command": [how to start it], "port": the port it listens on, "health": a path string (such as "/health") that '
       'answers HTTP 200 when it is ready, "smoke": {{"path": a real user-operation path, "status": 200, "contains": '
       'non-empty text its successful response must contain}}, "env": {{plain non-secret settings it needs}}}}, and start it in the test with exactly '
       'that command and env. It runs in its own container and is reached from outside it: it must listen on 0.0.0.0 '
       '(all interfaces), never 127.0.0.1 or localhost. Acceptance criteria:\n{}')
HARNESS_ID = 'end-to-end-harness'
HARNESS = ('Start tests/test_end_to_end.py with only its harness: a fixture that starts the program exactly as the README or '
           'the entry point documents it (a real process: server, command line or script, no backing systems unless the '
           'project documents fakes for them), waits until it is ready and stops it, and one test that it starts and '
           '(for a service) answers its health path with HTTP 200. Do not mock or patch the project\'s own code. When the '
           'program is a long-running service (a web app or API), also add deploy.json at the top of the repository, '
           '{{"command": [how to start it], "port": the port it listens on, "health": a path string (such as "/health"), '
           '"smoke": {{"path": a real user-operation path, "status": 200, "contains": non-empty text its successful response '
           'must contain}}, "env": {{plain non-secret settings it needs}}}}, and start it in the fixture with exactly that '
           'command and env, listening on 0.0.0.0 (never 127.0.0.1 or localhost). Leave the acceptance criteria to the next '
           'step; they are:\n{}')
PACKAGE_MIN_DAYS = 90  # a package the factory adds must have been on PyPI this long (typosquats, fresh malicious uploads)


def package_problems(requirements, fetch=None):
    """Why packages the factory wants to add are refused (None when all may be added): each must exist on PyPI and
    have its first release at least PACKAGE_MIN_DAYS old. FETCH(name) gives PyPI's JSON for a project, or None."""
    import datetime
    import urllib.error
    import urllib.request

    def pypi(name):
        try:
            with urllib.request.urlopen(f'https://pypi.org/pypi/{name}/json', timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
    fetch = fetch or pypi
    problems = []
    for requirement in requirements:
        name = requirement_name(requirement)
        data = fetch(name)
        if data is None:
            problems.append(f'{name} is not on PyPI')
            continue
        uploads = [f['upload_time_iso_8601'] for files in data.get('releases', {}).values() for f in files
                   if f.get('upload_time_iso_8601')]
        first = min(uploads, default=None)
        if first is None:
            problems.append(f'{name} has no released files')
            continue
        age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(first.replace('Z', '+00:00'))).days
        if age < PACKAGE_MIN_DAYS:
            problems.append(f'{name} first appeared on PyPI {age} days ago (at least {PACKAGE_MIN_DAYS} needed)')
    return ('packages refused: ' + '; '.join(problems) + '. Choose established packages or the standard library') if problems else None


def requirement_name(text):
    return re.split(r'[\[ <>=!~]', text, 1)[0].lower().replace('_', '-').replace('.', '-')


def declare_dependencies(repo, dependencies):
    """One commit adding DEPENDENCIES to the repository's manifest before any step (the steps' environment is prepared
    from it; a step may not change it). Returns the requirements now declared for the change."""
    import tomllib
    repo = Path(repo)
    pyproject, requirements = repo / 'pyproject.toml', repo / 'requirements.txt'
    if subprocess.run(['git', '-C', str(repo), 'status', '--porcelain', '--', 'pyproject.toml', 'requirements.txt'],
                      capture_output=True, text=True).stdout.strip():  # a commit here must not sweep in the owner's edits
        raise EngineError('the dependency manifest has uncommitted changes; commit or discard them first')
    if pyproject.is_file() and '[project]' in pyproject.read_text():
        original = pyproject.read_text()
        before = tomllib.loads(original)
        declared = before.get('project', {}).get('dependencies', [])
        have = {requirement_name(d) for d in declared}
        added = [d for d in dependencies if requirement_name(d) not in have]
        if added:
            # only inside the [project] table (other tables, e.g. [tool.hatch.envs.*], have `dependencies` too)
            new = 'dependencies = ' + json.dumps(declared + added)
            head = re.search(r'^\[project\][ \t]*\r?$', original, re.M)
            end = re.search(r'^\[', original[head.end():], re.M) if head else None
            start, stop = (head.end(), head.end() + end.start() if end else len(original)) if head else (0, 0)
            section = original[start:stop]
            line = re.compile(r'^dependencies\s*=\s*\[[^\]\n]*\][ \t]*$', re.M)
            if line.search(section):
                section = line.sub(lambda _: new, section, count=1)
            elif 'dependencies' not in before.get('project', {}):
                section = '\n' + new + section
            text = original[:start] + section + original[stop:]
            expected = dict(before, project=dict(before.get('project', {}), dependencies=declared + added))
            try:
                ok = tomllib.loads(text) == expected
            except tomllib.TOMLDecodeError:
                ok = False
            if not ok:  # proven: only project.dependencies changed, or nothing is written
                raise EngineError('could not add packages to pyproject.toml [project] safely; add them by hand: ' + ', '.join(added))
            pyproject.write_text(text)
        target = 'pyproject.toml'
    elif requirements.is_file():
        declared = [l.strip() for l in requirements.read_text().splitlines() if l.strip() and not l.startswith('#')]
        have = {requirement_name(d) for d in declared}
        added = [d for d in dependencies if requirement_name(d) not in have]
        if added:
            requirements.write_text(requirements.read_text().rstrip('\n') + '\n' + '\n'.join(added) + '\n')
        target = 'requirements.txt'
    else:
        raise EngineError('no pyproject.toml [project] table or requirements.txt to declare dependencies in')
    if added:
        git = ['git', '-C', str(repo), '-c', 'user.name=factory', '-c', 'user.email=factory@gflo.local']
        subprocess.run(git + ['add', target], check=True, capture_output=True)
        subprocess.run(git + ['commit', '-qm', 'Declare dependencies for the change: ' + ', '.join(added)], check=True, capture_output=True)
    return declared + added



REPAIR = """You repair a change whose build stopped. You get the change, its plan, the steps already accepted (their work
is kept), the step that failed with its result, acceptance message and the end of its log (or, when every step
was accepted but the final check rejected the change, its unmet criteria), and earlier repairs. Find
why it failed, then answer with one JSON object: {"diagnosis": one or two sentences naming the cause, "action":
"retry" (same remaining work, instructions corrected) or "replan" (different remaining steps) or "ask" (only when the
owner must decide something), "steps": the steps still to do for retry and replan, 1 to %d of {"id": a short name not
used before ("used_step_ids" lists all unavailable IDs, including failed and unstarted steps from earlier repairs),
"objective": a self-contained instruction that avoids the failure}, "dependencies": PyPI requirement
strings the remaining work needs that are not declared yet (may be empty), "question": for ask only}. Steps cannot edit
dependency manifests (pyproject.toml, requirements*.txt): declare packages in "dependencies". Prefer fixing over
asking; smaller steps fail less. "web" holds your earlier searches and their results. "earlier_attempts", when given, are earlier runs of the same request that failed as
described: avoid their approaches.""" % MAX_STEPS
MAX_REPAIRS = 2  # repair rounds per request before the owner hears that it stopped
MAX_MANIFEST_FIXES = 2  # targeted deploy.json fix rounds, outside the repair budget (control-plane#1 failed on its manifest 3 times)
MANIFEST_FIX = ('The deploy refuses deploy.json at the top of the repository: {}. Make deploy.json exactly this shape: '
                '{{"command": [how to start it], "port": the port number, "health": a path string such as "/health", '
                '"smoke": {{"path": a real user-operation path, "status": 200, "contains": non-empty text (at most 200 characters) '
                'its successful response contains}}, "env": {{plain non-secret settings}}}}, listening on 0.0.0.0. Where the code, '
                'README or end-to-end test disagree with it, make them agree. Change nothing else.')
MAX_DIAGNOSTICS = 2
MAX_INTERNAL_QUESTIONS = 2
DIAGNOSE = '''
You can investigate before deciding: answer {"action":"diagnose", "diagnosis":your hypothesis,
"target":one ID from diagnostic_targets}. The trusted controller returns a bounded operation observation.
You cannot supply URLs, headers, commands or credentials. Observations describe the declared target and time;
they do not establish that your candidate is deployed or replace its final tests. At most two observations.
Identify the failed layer and a discriminating check. If a repair repeats the same failure, split the remaining
work into smaller independently testable steps. Keep accepted work and original acceptance requirements.'''
MAX_SEARCHES = 2  # web searches a repair may make before it decides (owner 2026-12-11: explore outside to get unstuck)
WEB_CHARS = 8000  # characters of results and top page a search brings back
SEARCH = """

You may look something up on the web first: answer {"action": "search", "diagnosis": what you suspect, "query": a
short web query}. The results (and the text of the top page) come back and you answer again; at most %d searches.
Queries go to public search engines: ask only about public software (an error message from a library, a package's
API, a tool's option), never with the project's own names, hosts, addresses or code.""" % MAX_SEARCHES
PRIVATE = re.compile(r'lmgx|gradrix|\bts\.vpn\b|\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){1,3}\b', re.I)  # never sent to a search engine


def check_search(answer, searches_left):
    """None when ANSWER is a search the repair may make now."""
    query = str(answer.get('query') or '').strip()
    if searches_left <= 0:
        return 'no searches left: decide with what you have (retry, replan or ask)'
    if not query or len(query) > 200:
        return 'search needs a short "query" (at most 200 characters)'
    if PRIVATE.search(query):
        return 'the query names something private (a host, an address, an owner); ask only about public software'
    return None
LOG_TAIL = 6000  # characters of the failed step's log shown to the repair


def check_repair(answer, used):
    if not isinstance(answer, dict) or answer.get('action') not in ('retry', 'replan', 'ask'):
        return 'action must be "retry", "replan" or "ask"'
    if not str(answer.get('diagnosis') or '').strip():
        return 'diagnosis is empty'
    if answer['action'] == 'ask':
        return None if str(answer.get('question') or '').strip() else 'ask needs a question'
    problem = check_plan({'steps': answer.get('steps'), 'dependencies': answer.get('dependencies', [])})
    if problem:
        return problem
    reused = sorted({s['id'] for s in answer['steps']} & used)
    return f'step ids already used: {", ".join(reused)}; choose new ones' if reused else None



LATER = re.compile(r'\.(css|scss|svg|png|jpg|ico|lock|map|min\.js)$|(^|/)(package-lock\.json|uv\.lock)$')


def patch_limit(registry, model):
    """Characters of patch the final check is shown: half the model's context at about 3 characters a token."""
    context = registry['models'].get(model, {}).get('args', {}).get('c')
    return max(PATCH_LIMIT, int(context * 3 * 0.5)) if context else PATCH_LIMIT


def patch_view(integration, base, limit):
    """The whole change since BASE, file by file, code and tests before stylesheets, images and lock files; files that
    do not fit are named, not silently cut (control-plane#1: a 60,000-character cut hid every view from the check)."""
    names = subprocess.run(['git', '-C', str(integration), 'diff', '--name-only', '-z', base, 'HEAD'], check=True,
                           capture_output=True, text=True).stdout.split('\0')  # -z: unquoted names (QA: non-ASCII)
    parts, omitted, size = [], [], 0
    for name in sorted(filter(None, names), key=lambda n: (bool(LATER.search(n)), n)):
        diff = subprocess.run(['git', '-C', str(integration), 'diff', base, 'HEAD', '--', name], check=True,
                              capture_output=True, text=True).stdout
        if not diff or size + len(diff) > limit:  # nothing shown is named, never silently dropped
            omitted.append(name)
            continue
        parts.append(diff)
        size += len(diff)
    return ''.join(parts), omitted



def acceptance_items(intent):
    return [{'id': f'A{i}', 'criterion': text} for i, text in enumerate(intent['acceptance'], 1)]


def check_final(answer, expected):
    if not isinstance(answer, dict) or answer.get('decision') not in ('accept', 'reject'):
        return 'decision must be "accept" or "reject"'
    criteria = answer.get('criteria')
    if not isinstance(criteria, list) or not criteria or not all(isinstance(c, dict) and isinstance(c.get('met'), bool)
                                                              for c in criteria):
        return 'criteria must be a non-empty list of {id, criterion, met, evidence}'
    wanted = {c['id']: c['criterion'] for c in expected}
    ids = [c.get('id') for c in criteria]
    if len(ids) != len(wanted) or any(not isinstance(i, str) for i in ids) or set(ids) != set(wanted):
        return 'return exactly one result for each supplied acceptance id'
    if any(c.get('criterion') != wanted[c['id']] or not isinstance(c.get('evidence'), str) or not c['evidence'].strip()
           for c in criteria):
        return 'every result needs the exact criterion text and non-empty evidence'
    if answer['decision'] == 'accept' and not all(c['met'] for c in criteria):
        return 'decision is accept but a criterion is not met'
    return None


def tree(repo, limit=300):
    files = subprocess.run(['git', '-C', str(repo), 'ls-files'], check=True, capture_output=True, text=True).stdout.split()
    return '\n'.join(files[:limit]) + (f'\n... and {len(files) - limit} more files' if len(files) > limit else '')


class Record:
    """OUT/record.json (current state) plus OUT/events.jsonl (every stage as it finished)."""

    def __init__(self, out):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.path = self.out / 'record.json'
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self, stage, value, **fields):
        self.data[stage] = value
        self.data.update(fields)
        from gflo import checkpoint
        checkpoint.save(self.path, self.data)
        with (self.out / 'events.jsonl').open('a') as events:
            events.write(json.dumps({'at': round(time.time(), 3), 'stage': stage, **fields}) + '\n')


def run_request(text, repo, out, *, config, registry, client_for, run_steps, add_dependencies=False, earlier=(), plan=None,
                web=None, examples=(), diagnostics=None):
    """Run the existing request engine within one durable, cross-process budget."""
    from gflo.budget import Budget
    config = dict(config)
    config['budget_file'] = str(Path(config.get('budget_file', Path(out) / 'request-budget.json')).resolve())
    if diagnostics is None and config.get('diagnostic_policy_file'):
        from gflo.diagnostics import Registry
        diagnostics = Registry.from_file(config['diagnostic_policy_file'], candidate_root=repo,
                                         cache_dir=(Path(out) / 'diagnostics').resolve())
    budget = Budget.from_config(config)
    with budget.deadline():
        return _run_request(text, repo, out, config=config, registry=registry, client_for=client_for,
                            run_steps=run_steps, add_dependencies=add_dependencies, earlier=earlier, plan=plan, web=web, examples=examples,
                            diagnostics=diagnostics)


def _run_request(text, repo, out, *, config, registry, client_for, run_steps, add_dependencies=False, earlier=(), plan=None,
                 web=None, examples=(), diagnostics=None):
    """Drive one request through the stages; returns the record. CLIENT_FOR(role, role_config) gives a model client;
    RUN_STEPS(spec_path, queue_out, coder_config) runs the change queue and returns its report dict. ADD_DEPENDENCIES:
    the plan's new packages are committed to REPO's manifest before the steps (the caller owns REPO); otherwise a plan
    that needs them stops with a question for the owner. EARLIER: earlier attempts at the same request
    (request.py earlier_attempts), shown to the planner and to repairs so a new attempt does not repeat a failed one. PLAN:
    a plan made elsewhere (the hybrid master for a last attempt, ops/factory/master_plan.sh): used when it passes the
    planner's own checks, else the local planner plans and the record says why. WEB(query): web search results as text
    (the research zone), offered to repairs (MAX_SEARCHES per repair); None: no search."""
    repo = Path(repo).resolve()
    record = Record(out)
    policy_hash = diagnostics.policy_hash if diagnostics else None
    if 'request' in record.data and record.data.get('diagnostic_policy_hash') != policy_hash:
        raise EngineError('diagnostic policy changed since this request started; use a new run')
    import hashlib
    from gflo.worker import skill_prompt
    slots = modes.resolve(config, registry)
    profiles = {name: {'model': slot.model, 'kind': slot.kind,
                       'skill_sha256': hashlib.sha256(skill_prompt(modes.role_config(config, registry, name)).encode()).hexdigest()}
                for name, slot in slots.items()}
    if record.data.get('request', text) != text or record.data.get('repo', str(repo)) != str(repo):
        raise EngineError(f'{record.path} belongs to another request; use a new --out directory')
    if 'request' not in record.data:
        record.save('request', text, repo=str(repo), status='started', profiles=profiles, diagnostic_policy_hash=policy_hash)
    elif record.data.get('profiles', profiles) != profiles:
        raise EngineError('role model or skill changed since this request started; use a new run')
    if earlier and 'earlier' not in record.data:
        record.save('earlier', list(earlier))
    earlier = record.data.get('earlier', [])
    modes.resolve(config, registry)

    def role(name):
        local = modes.role_config(config, registry, name)
        return client_for(name, local), local

    if 'intent' not in record.data:
        client, local = role('intent')
        record.save('intent', ask_json(client, local, INTENT, json.dumps({'request': text, 'files': tree(repo)}),
                                       check_intent, 'intent'))
    intent = record.data['intent']
    if intent.get('question'):
        record.save('outcome', {'question': intent['question']}, status='needs owner')
        return record.data

    if 'plan' not in record.data:
        client, local = role('planner')
        brief = {k: intent[k] for k in ('objective', 'acceptance', 'out_of_scope') if k in intent}
        given = None
        if plan is not None:
            problem = (check_plan(plan) if isinstance(plan, dict) else 'not a JSON object') or check_different(plan, earlier) or \
                package_problems([d.strip() for d in plan.get('dependencies', [])])
            if problem:
                record.save('given_plan', {'refused': problem})
            else:
                given = dict(plan, by='master')
        kept = [step for carried in config.get('carried') or [] for step in carried.get('steps', [])]
        plan = given or ask_json(client, local, PLAN + (PLAN_AGAIN if earlier else '') + (PLAN_KEPT if kept else ''),
                        json.dumps({'change': brief, 'files': tree(repo), 'successful_experiences': list(examples),
                                    **({'earlier_attempts': earlier} if earlier else {}),
                                    **({'already_done': kept} if kept else {})}),
                        lambda a: check_plan(a) or check_different(a, earlier) or package_problems([d.strip() for d in a.get('dependencies', [])]), 'plan')
        # every change ends with a test that runs it as its user would (control-plane#1: the final check read the
        # code and accepted, and the main page's API returned a server error when the app was started)
        plan['steps'] = [s for s in plan['steps'] if s['id'] != E2E_ID] + [
            {'id': E2E_ID, 'objective': E2E.format('\n'.join('- ' + c for c in intent['acceptance']))}]
        record.save('plan', plan)
    steps = record.data['plan']['steps']
    if 'dependencies' not in record.data:
        wanted = [d.strip() for d in record.data['plan'].get('dependencies', [])]
        if wanted and not add_dependencies:
            question = ('The change needs these packages, which the project does not declare: ' + ', '.join(wanted)
                        + '. Add them to its manifest (or allow the factory to), then reply.')
            record.save('outcome', {'question': question}, status='needs owner')
            return record.data
        record.save('dependencies', declare_dependencies(repo, wanted) if wanted else [])

    coder = record.out / 'coder-config.json'
    coder.write_text(json.dumps(modes.role_config(config, registry, 'coder'), indent=1) + '\n')

    def run_round(name, base, round_steps):
        """One change-queue round on BASE (the source repository, or the previous round's integration clone)."""
        # A repair planner controls the repairs, never whether the final behavioral gate runs.
        gate_id = E2E_ID if name == 'queue' else f'{E2E_ID}-{name}'
        criteria = '\n'.join('- ' + c for c in intent['acceptance'])
        # the end-to-end test comes in two steps, its harness first, until a round has accepted the harness: one step
        # doing harness, deploy.json and every criterion took 2 attempts in one control-plane#1 run and ran out of all 3
        # in the next (2026-12-13); a round that stopped before its harness leaves the next round without one
        built = any(((json.loads(q.read_text()).get('done') or {}).get(HARNESS_ID) or {}).get('status') == 'accepted'
                    for q in record.out.glob('queue*/queue.json'))
        harness = [] if built else [{'id': HARNESS_ID, 'objective': HARNESS.format(criteria)}]
        round_steps = [s for s in round_steps if not s['id'].startswith(E2E_ID)] + harness + [
            {'id': gate_id, 'objective': E2E.format(criteria)}]
        note = FIXED.format(', '.join(record.data['dependencies']) or 'those already declared, else the standard library only')
        spec = record.out / f'{name}-spec.json'
        spec.write_text(json.dumps({'repo': str(base), 'pytest_args': config.get('pytest_args', 'tests'),
                                    'env': config.get('env', []),
                                    'steps': [{'id': s['id'], 'objective': s['objective'] + '\n\n' + note} for s in round_steps]},
                                   indent=1) + '\n')
        report = run_steps(spec, record.out / name, coder)
        state = record.out / name / 'queue.json'  # absent when the queue could not start (e.g. dirty repository)
        queue = json.loads(state.read_text()) if state.exists() else {'done': {}}
        return {'queue': name, 'e2e_id': gate_id, 'base': str(base), 'committed': report['committed'], 'steps': report['steps'],
                'report': report['report'], 'done': {k: {f: v.get(f) for f in ('status', 'run', 'commit', 'detail', 'acceptance')
                                                         if f in v} for k, v in queue['done'].items()}}

    if 'base' not in record.data:  # where the change is shown from: before work carried from an earlier run, if any
        record.save('base', config.get('change_base') or subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                                                                        check=True, capture_output=True, text=True).stdout.strip())
    if 'steps' not in record.data:
        record.save('steps', run_round('queue', repo, steps))
    while True:
        repairs = record.data.get('repairs', [])
        if repairs and repairs[-1].get('queue') and repairs[-1]['queue'] != record.data['steps']['queue']:
            pending = repairs[-1]  # a repair decided but its round not run yet (an interrupted run continues)
            record.save('steps', run_round(pending['queue'], record.out / record.data['steps']['queue'] / 'integration'
                                           if (record.out / record.data['steps']['queue'] / 'integration').exists()
                                           else Path(record.data['steps']['base']), pending['steps']))
            continue
        last = record.data['steps']
        integration = record.out / last['queue'] / 'integration'
        accepted = [k for k, v in last['done'].items() if v.get('commit')]
        if last['committed'] >= last['steps']:
            head = subprocess.run(['git', '-C', str(integration), 'rev-parse', 'HEAD'], check=True,
                                  capture_output=True, text=True).stdout.strip()
            gate = last['done'].get(last.get('e2e_id', ''), {})
            if gate.get('status') != 'accepted' or gate.get('commit') != head:
                record.save('outcome', {'stopped_at': 'final end-to-end evidence missing or stale; start a new run'},
                            status='stopped', verification=None)
                return record.data
            if record.data.get('integration') != str(integration):
                record.save('integration', str(integration))
            expected = acceptance_items(intent)
            verified = record.data.get('verification')
            if verified and verified.get('commit') != head:
                record.save('final', None, verification=None)
            if (record.data.get('final') or {}).get('decision') == 'accept' and check_final(record.data['final'], expected):
                record.save('final', None, verification=None)
            problem = deploy_problem(integration, config.get('protected_env') or ())
            fixes = [r for r in repairs if r.get('kind') == 'manifest']
            if problem and not record.data.get('final') and len(fixes) < MAX_MANIFEST_FIXES:
                # a mechanical contract: one targeted step (and the end-to-end gate) fixes it, not a whole repair round
                number = len(fixes) + 1
                record.save('repairs', repairs + [{'kind': 'manifest', 'after': last['queue'], 'failed_step': 'deploy manifest',
                                                  'diagnosis': problem, 'action': 'retry', 'queue': f'manifest-{number}',
                                                  'steps': [{'id': f'deploy-manifest-{number}',
                                                             'objective': MANIFEST_FIX.format(problem)}]}])
                continue
            if problem and not record.data.get('final'):  # the deploy would refuse it: repaired like a rejection
                record.save('final', {'decision': 'reject', 'summary': 'deploy.json would be refused by the deploy: ' + problem,
                                     'criteria': [{'criterion': 'deploy.json is what the deploy accepts', 'met': False,
                                                   'evidence': problem}]})
            if not record.data.get('final'):
                client, local = role('qa')
                limit = PATCH_LIMIT if local['model'].startswith('codex:') else patch_limit(registry, local['model'])
                patch, omitted = patch_view(integration, record.data['base'], limit)
                brief = {'request': text, 'objective': intent['objective'], 'acceptance': expected, 'patch': patch,
                         'omitted_files': omitted}
                record.save('final', ask_json(client, local, FINAL, json.dumps(brief),
                                              lambda a: check_final(a, expected), 'final acceptance'))
            final = record.data['final']
            if final['decision'] == 'accept':
                receipt = {'version': 1, 'commit': head, 'queue': last['queue'], 'e2e': last['e2e_id'], 'criteria': expected}
                if record.data.get('verification') != receipt:
                    record.save('verification', receipt)
                record.save('outcome', {'summary': final.get('summary', '')}, status='delivered')
                return record.data
            # rejected: the unmet criteria are the evidence for a repair round, like a failed step's log
            failed, stop, status = 'final check', {'summary': final.get('summary', '')}, 'rejected'
            extra = {'final_check': {'summary': final.get('summary', ''),
                                     'unmet': [c for c in final['criteria'] if not c['met']]}}
        else:
            failed = next((k for k, v in last['done'].items() if not v.get('commit')), None) or 'queue did not start'
            log = record.out / last['queue'] / 'steps' / failed / 'run.log'
            stop, status = {'stopped_at': failed}, 'stopped'
            extra = {'failed_step': failed, 'result': last['done'].get(failed, {}),
                     'log_tail': log.read_text(errors='replace')[-LOG_TAIL:] if log.exists() else ''}
        planned = [r for r in repairs if r.get('kind') != 'manifest']
        if len(planned) >= MAX_REPAIRS:
            record.save('outcome', dict(stop, repairs=len(planned)), status=status)
            return record.data
        evidence = {'change': {k: intent[k] for k in ('objective', 'acceptance') if k in intent},
                    'plan': record.data['plan']['steps'], 'accepted': accepted, **extra,
                    'earlier_repairs': [{k: r[k] for k in ('failed_step', 'diagnosis', 'action')} for r in repairs],
                    'files': tree(integration if integration.exists() else repo),
                    **({'earlier_attempts': earlier} if earlier else {})}
        used = {s['id'] for s in record.data['plan']['steps']} | {s['id'] for r in repairs for s in r.get('steps', [])}
        evidence['used_step_ids'] = sorted(used)
        candidate_tree = subprocess.run(['git', '-C', str(integration if integration.exists() else repo),
                                         'rev-parse', 'HEAD^{tree}'], check=True, capture_output=True, text=True).stdout.strip()
        result = last['done'].get(failed, {})
        patch_path = Path(result['patch']) if result.get('patch') else None
        failed_patch = hashlib.sha256(patch_path.read_bytes()).hexdigest() if patch_path and patch_path.is_file() else None
        fingerprint = hashlib.sha256(json.dumps({'tree': candidate_tree, 'patch': failed_patch,
            'acceptance': result.get('acceptance'), 'detail': result.get('detail'),
            'unmet': extra.get('final_check')}, sort_keys=True).encode()).hexdigest()
        repeated = [r for r in repairs if r.get('failure_fingerprint') == fingerprint]
        evidence['same_failure_repetitions'] = len(repeated)
        client, local = role('planner')
        searches, observations, clarifications = [], [], []
        targets = diagnostics.targets if diagnostics else {}
        from gflo.review import QUESTION_SYSTEM
        question_context = text + '\n\nAccepted intent: ' + json.dumps(intent) + '\n\nController repair evidence: ' + json.dumps(evidence)

        def validate_recovery(answer):
            if not isinstance(answer, dict):
                return 'repair must be a JSON object'
            if answer.get('action') == 'search':
                return check_search(answer, left)
            if answer.get('action') == 'diagnose':
                if len(observations) >= MAX_DIAGNOSTICS:
                    return 'no diagnostics left; decide on a repair, smaller remaining steps or a necessary owner question'
                if set(answer) != {'action', 'diagnosis', 'target'} or answer.get('target') not in targets:
                    return 'diagnose requires diagnosis and one approved target ID only'
                return None if str(answer.get('diagnosis', '')).strip() else 'diagnosis is empty'
            problem = check_repair(answer, used)
            if problem:
                return problem
            if repeated and answer['action'] in ('retry', 'replan'):
                if answer['action'] != 'replan' or len(answer['steps']) < 2:
                    return 'the same candidate and failure recurred; replan into at least two smaller testable steps instead of another blind retry'
                previous = [s['objective'].strip() for s in repeated[-1].get('steps', [])]
                if [s['objective'].strip() for s in answer['steps']] == previous:
                    return 'renaming step IDs does not decompose the repeated failing work'
            return None if answer['action'] == 'ask' else package_problems([d.strip() for d in answer.get('dependencies', [])])

        while True:  # a repair may search the web before it decides
            left = MAX_SEARCHES - len(searches) if web else 0
            brief = dict(evidence, diagnostic_targets=targets, observations=observations,
                         internal_clarifications=clarifications, **({'web': searches} if searches else {}))
            answer = ask_json(client, local, REPAIR + DIAGNOSE + (SEARCH if web else ''), json.dumps(brief),
                              validate_recovery, 'repair')
            if answer['action'] == 'diagnose':
                from gflo.budget import Budget
                remaining = Budget.from_config(config).remaining()
                candidate = subprocess.run(['git', '-C', str(integration if integration.exists() else repo),
                                            'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
                observation = diagnostics.probe(answer['target'], timeout=min(10, remaining), candidate_commit=candidate)
                observations.append(observation)
                record.save('diagnostic_observations', record.data.get('diagnostic_observations', []) + [observation])
                continue
            if answer['action'] == 'ask':
                if len(clarifications) >= MAX_INTERNAL_QUESTIONS:
                    raise EngineError('repair kept asking technical questions after bounded internal clarification')
                reviewer, review_config = role('qa')

                def check_question(value):
                    if not isinstance(value, dict) or set(value) != {'needed', 'basis', 'guidance'} or \
                            type(value.get('needed')) is not bool or not isinstance(value.get('basis'), str) or \
                            len(value['basis'].strip()) < 8 or value['basis'] not in question_context or \
                            not isinstance(value.get('guidance'), str) or not 1 <= len(value['guidance'].strip()) <= 4000:
                        return 'question assessment needs a grounded decision and guidance'
                    return None

                assessment = ask_json(reviewer, review_config, QUESTION_SYSTEM,
                                      json.dumps({'objective': question_context, 'question': answer['question']}),
                                      check_question, 'repair question assessment')
                record.save('question_assessments', record.data.get('question_assessments', []) +
                            [dict(question=answer['question'], **assessment)])
                if not assessment['needed']:
                    clarifications.append(dict(question=answer['question'], **assessment))
                    continue
                break
            if answer['action'] != 'search':
                break
            try:
                found = web(answer['query'].strip())
            except Exception as error:  # noqa: BLE001  the zone down or a page refused: the repair decides without it
                found = f'search failed: {error}'
            searches.append({'query': answer['query'].strip(), 'results': str(found)[:WEB_CHARS]})
        repair = {'after': last['queue'], 'failed_step': failed, 'diagnosis': answer['diagnosis'], 'action': answer['action'],
                  'failure_fingerprint': fingerprint,
                  'observations': observations, 'internal_clarifications': clarifications,
                  **({'searches': [s['query'] for s in searches]} if searches else {})}
        if answer['action'] == 'ask':
            record.save('repairs', repairs + [repair])
            record.save('outcome', {'question': answer['question']}, status='needs owner')
            return record.data
        base = integration if integration.exists() else Path(last['base'])
        wanted = [d.strip() for d in answer.get('dependencies', [])]
        if wanted:
            if not add_dependencies:
                record.save('repairs', repairs + [repair])
                record.save('outcome', {'question': 'The change needs these packages, which the project does not declare: '
                                        + ', '.join(wanted) + '. Add them to its manifest (or allow the factory to), then reply.'},
                            status='needs owner')
                return record.data
            record.save('dependencies', declare_dependencies(base, wanted))
        repair.update(queue=f'queue-r{len(repairs) + 1}', steps=[{'id': s['id'], 'objective': s['objective']} for s in answer['steps']])
        if record.data.get('final'):
            repair['final_check'] = record.data['final']  # kept with the repair; the next round gets a fresh check
        record.save('repairs', repairs + [repair], final=None)  # one write: a crash cannot drop the rejection


def show(out):
    """The run, replayed from its record in plain Markdown."""
    data = Record(out).data
    if not data:
        return f'No request recorded in {out}\n'
    lines = [f'# Request: {data["status"]}', '', data['request'], '']
    intent = data.get('intent')
    if intent:
        if intent.get('question'):
            lines += ['## Question for the owner', '', intent['question'], '']
        else:
            lines += ['## Intent', '', intent['objective'], '', 'Acceptance:'] + [f'- {c}' for c in intent['acceptance']] + ['']
    if data.get('plan'):
        lines += ['## Plan', ''] + [f'{i}. `{s["id"]}`: {s["objective"]}' for i, s in enumerate(data['plan']['steps'], 1)] + ['']
    if data.get('dependencies'):
        lines += ['Packages declared for the change: ' + ', '.join(data['dependencies']), '']
    if data.get('steps'):
        lines += ['## Steps', '', f'{data["steps"]["committed"]} of {data["steps"]["steps"]} committed.', '']
        lines += [f'- `{k}`: {v.get("status")}' + (f' (commit `{v["commit"][:12]}`)' if v.get('commit') else '')
                  for k, v in data['steps']['done'].items()] + ['']
    if data.get('repairs'):
        lines += ['## Repairs', ''] + [f'- after `{r["failed_step"]}` stopped: {r["diagnosis"]} ({r["action"]}'
                                         + (f', round `{r["queue"]}`' if r.get('queue') else '') + ')' for r in data['repairs']] + ['']
    if data.get('final'):
        lines += ['## Final acceptance', '', f'Decision: {data["final"]["decision"]}. {data["final"].get("summary", "")}', '']
        lines += [f'- {"met" if c["met"] else "NOT met"}: {c.get("criterion", "")} ({c.get("evidence", "")})'
                  for c in data['final']['criteria']] + ['']
    return '\n'.join(lines)


def queue_runner(state, environment_store):
    """RUN_STEPS for run_request: the change queue as `python -m gflo queue run` (it prepares the environment)."""
    def run_steps(spec, queue_out, coder_config):
        command = [sys.executable, '-m', 'gflo', '--state', str(Path(state).resolve()), '--config', str(coder_config),
                   'queue', 'run', str(spec), '--out', str(queue_out), '--environment-store', str(Path(environment_store).resolve())]
        from gflo.budget import Budget
        import os
        import signal
        budget = Budget.from_config(json.loads(Path(coder_config).read_text()))
        process = subprocess.Popen(command, cwd=HERE.parents[1], start_new_session=True)
        try:
            while True:  # the deadline moves on while the GPU lease is paused (gflo/budget.py), so it is re-read: a wait
                try:  # fixed at the start killed gflo#2's queue on a deadline that had moved (2026-12-12)
                    process.wait(timeout=min(budget.remaining(), 60) if budget else None)
                    break
                except subprocess.TimeoutExpired:
                    continue  # remaining() raises BudgetExceeded once the deadline has really passed
        except BaseException:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise
        done = Path(queue_out) / 'queue.json'
        report = json.loads(done.read_text()) if done.exists() else {'done': {}}
        return {'committed': sum(bool(v.get('commit')) for v in report['done'].values()),
                'steps': len(json.loads(Path(spec).read_text())['steps']), 'report': str(Path(queue_out) / 'report.md')}
    return run_steps


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('request_file')
    run.add_argument('--repo', required=True)
    run.add_argument('--out', required=True)
    run.add_argument('--config', required=True, help='factory config: model / roles / mode (ops/factory/modes.py)')
    run.add_argument('--state', default='.gflo')
    run.add_argument('--environment-store', default='.gflo/environments')
    run.add_argument('--add-dependencies', action='store_true', help='commit the plan\'s new packages to the repository before the steps')
    sub.add_parser('show').add_argument('out')
    args = parser.parse_args(argv)
    if args.command == 'show':
        print(show(args.out), end='')
        return 0
    from gflo.hosted import client_for
    config = json.loads(Path(args.config).read_text())

    data = run_request(Path(args.request_file).read_text(), args.repo, args.out, config=config,
                       registry=json.loads(REGISTRY.read_text()),
                       client_for=client_for,
                       run_steps=queue_runner(args.state, args.environment_store),
                       add_dependencies=args.add_dependencies)
    print(show(args.out), end='')
    return 0 if data['status'] == 'delivered' else 2


if __name__ == '__main__':
    sys.exit(main())
