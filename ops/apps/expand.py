"""Spec expander: a short wish for a static web app → specification, implementation steps and browser tests.

  expand.py NAME "WISH" OUT --config CONFIG [--raw]

Writes OUT/task (a gflo task: objective, source/, acceptance/ with ops/apps/static_check.py), OUT/tests (pytest-
playwright tests that gate staging and production in ops/apps/factory.py) and OUT/spec.json. The expander model
(CONFIG's model, at its reasoning level) gets the hosting facts and lessons from earlier runs. Guards before anything
is built: the tests must parse, and they must fail on a blank page (tests that pass on nothing test nothing); a guard
failure is sent back to the expander once. --raw writes the same task with only the wish and the hosting facts, and a
smoke test as the gate: the comparison arm for unit 19.
"""
import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO))
import ship  # noqa: E402

PLATFORM = """Hosting facts (fixed; the app must work within them):
- Plain static files served as-is: index.html at the top, plus .css, .js and images. No build step, no server code,
  no frameworks or packages, no network requests to other sites.
- Served with Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data:. So all JavaScript lives in .js files (no inline <script> code, no onclick= attributes) and
  nothing is loaded from elsewhere (no web fonts or CDNs).
- People open it on desktops and on phones (about 390x844, touch)."""

SMOKE = '''def test_page_loads_without_errors(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto("/")
    assert page.inner_text("body").strip()
    assert not errors, errors
'''

SYSTEM = """You turn a short wish for a small static web app into a build specification for a coding model, and into
end-to-end browser tests that decide whether the build does what the wish means.

""" + PLATFORM + """

Write for a capable but literal coding model that sees only your objective:
- Behaviour first, from the user's point of view, including the playful or emotional intent of the wish; then an
  element contract (ids and visible texts the tests rely on), edge cases, and how it must behave on a phone.
- Then numbered implementation steps: files to create, what each contains, the event handling and calculations.
- Do not ask for tests from the coder; do not ask for a tests/ folder.

Tests: Python, pytest-playwright, using the `page` fixture and relative URLs (`page.goto("/")`); for phones create a
context from the `browser` fixture with is_mobile=True, has_touch=True and navigate to the `base_url` fixture.
Approach elements like a person: move the mouse in steps (`page.mouse.move(x, y, steps=10)`), tap on phones. For
time-dependent behaviour call `page.clock.install(time=datetime.datetime(...))` with a datetime (a bare number is read as
seconds) before `page.goto`, then `page.clock.pause_at(...)` or `run_for(ms)` so the clock does not run on while you read. Each test
starts from a fresh page and expects exactly the state its own steps leave (a deleted item stays deleted after a reload). Compute every expected number in the test code from the
inputs (for example `expected = f"{50 * 1.20 / 3:.2f}"`), never as a literal you worked out yourself. Check visible results by text
or by your element contract. Fail on JavaScript errors (`page.on("pageerror", ...)`). Every test must fail on a
blank page. 3 to 6 tests.

Return ONLY a JSON object: {"objective": "...", "steps": ["...", ...], "tests": "<python source of one test file>"}."""


def ask(client, system, user, timeout=1800):
    body = {'model': client.config['model'], 'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
            'temperature': 0.3, 'max_tokens': 32768, 'reasoning_effort': client.config.get('reasoning', 'medium'),
            'chat_template_kwargs': {'enable_thinking': True}, 'response_format': {'type': 'json_object'}}
    response = client.request('/v1/chat/completions', body, timeout=timeout)
    choice = response['choices'][0]
    try:
        return json.loads(choice['message']['content'])
    except (ValueError, TypeError) as error:  # cut off or not JSON: a refusal the expander gets to correct
        return {'_unreadable': f'answer was not one complete JSON object (finish_reason {choice.get("finish_reason")}): {error}'}


def outcome(output):
    """(failed, passed) counts from pytest's summary line."""
    count = lambda word: sum(int(n) for n in re.findall(r'(\d+) ' + word, output))
    return count('failed') + count('error'), count('passed')


def guard(spec, remote):
    """Problems with an expanded spec, or [] when it may be built."""
    if '_unreadable' in spec:
        return [spec['_unreadable'] + '; keep the objective and tests shorter']
    problems = []
    if not isinstance(spec.get('objective'), str) or len(spec['objective']) < 200:
        problems.append('objective missing or too short')
    if not isinstance(spec.get('steps'), list) or not spec['steps']:
        problems.append('steps missing')
    try:
        tree = ast.parse(spec.get('tests') or '')
        names = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith('test_')]
        if not names:
            problems.append('tests define no test_ functions')
    except SyntaxError as error:
        return problems + [f'tests do not parse: {error}']
    if problems:
        return problems
    with tempfile.TemporaryDirectory() as scratch:
        blank, tests = Path(scratch) / 'blank', Path(scratch) / 'tests'
        blank.mkdir()
        tests.mkdir()
        (blank / 'index.html').write_text('<!doctype html><title>blank</title>')
        (tests / 'test_app.py').write_text(spec['tests'])
        _, out = remote.stage(blank, tests)
    failed, passed = outcome(out)
    errors = sum(int(n) for n in re.findall(r'(\d+) errors?\b', out))
    if errors:  # a test that cannot even run (unknown fixture, syntax at import) fails everywhere and tests nothing
        problems.append(f'{errors} tests errored instead of failing on a blank page; use only the page, browser and base_url fixtures:\n{out[-1500:]}')
    elif failed == 0 or passed:
        problems.append(f'on a blank page {passed} tests passed and {failed} failed; every test must fail there:\n{out[-1500:]}')
    return problems


def objective_text(spec):
    return spec['objective'].rstrip() + '\n\nImplementation steps:\n' + '\n'.join(
        f'{i}. {step}' for i, step in enumerate(spec['steps'], 1)) + '\n\n' + PLATFORM


def write_task(out, name, objective, tests):
    task, gate = Path(out) / 'task', Path(out) / 'tests'
    for path in (task, gate):
        if path.exists():
            shutil.rmtree(path)
    (task / 'source').mkdir(parents=True)
    (task / 'acceptance').mkdir()
    gate.mkdir()
    (task / 'source' / 'README.md').write_text(f'# {name}\n\nA small static web app (plain files, no build step).\n')
    shutil.copy2(HERE / 'static_check.py', task / 'acceptance' / 'check.py')
    check = ['python', '-I', '/acceptance/check.py']
    (task / 'task.json').write_text(json.dumps({'repo': 'source', 'objective': objective, 'acceptance': 'acceptance',
                                                'checks': [check], 'test_command': check, 'max_attempts': 3,
                                                'max_turns': 30}, indent=1) + '\n')
    (gate / 'test_app.py').write_text(tests)
    subprocess.run(['git', 'init', '-q'], cwd=task / 'source', check=True)
    subprocess.run(['git', 'add', '-A'], cwd=task / 'source', check=True)
    subprocess.run(['git', '-c', 'user.email=factory@gflo', '-c', 'user.name=gflo', 'commit', '-qm', 'start'], cwd=task / 'source', check=True)


def expand(name, wish, out, client, remote, raw=False, skill=''):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if raw:
        spec = {'arm': 'raw', 'wish': wish}
        write_task(out, name, wish.rstrip() + '\n\n' + PLATFORM, SMOKE)
    else:
        user = f'Wish: {wish}'
        spec, problems = None, None
        for _ in range(2):  # one corrected retry
            spec = ask(client, SYSTEM + skill, user)
            problems = guard(spec, remote)
            if not problems:
                break
            user = f'Wish: {wish}\n\nYour previous answer was refused by the controller:\n' + '\n'.join(problems) + \
                   '\n\nReturn a corrected, complete JSON object.'
        if problems:
            raise SystemExit(f'{name}: expanded spec refused: ' + '; '.join(p[:300] for p in problems))
        spec.update(arm='expanded' + ('+skill' if skill else ''), wish=wish)
        write_task(out, name, objective_text(spec), spec['tests'])
    (out / 'spec.json').write_text(json.dumps(spec, indent=1) + '\n')
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name')
    parser.add_argument('wish')
    parser.add_argument('out')
    parser.add_argument('--config', required=True)
    parser.add_argument('--raw', action='store_true')
    parser.add_argument('--skill', help='a skill (SKILL.md or its directory) appended to the expander\'s instructions, as role benchmark arms do')
    args = parser.parse_args()
    from gflo.worker import ModelWorker
    client = ModelWorker(json.loads(Path(args.config).read_text()), None)
    from gflo.worker import skill_prompt
    skill = skill_prompt({'skill_file': args.skill}) if args.skill else ''
    spec = expand(args.name, args.wish, args.out, client, ship.DockerRemote(), raw=args.raw, skill=skill)
    print(json.dumps({k: (v if k != 'tests' else f'{len(v.splitlines())} lines') for k, v in spec.items()}, indent=1)[:3000])


if __name__ == '__main__':
    main()
