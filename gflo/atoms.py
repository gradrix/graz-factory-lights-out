"""Atoms: the unit of work for a local coding model (owner 2026-12-13, ".scratch" decision on atom-based steps).

Measured on control-plane#1 (32 steps, 2026-12-13): the local coder accepted 26 steps in a median of 1 attempt, 24 turns
and 24k tokens of context; the 6 it failed were open-ended steps ("isolate", "restore", "validate") with a median of
105 turns and 44k tokens (max 98k). An atom keeps a step in the shape that succeeds:

- one behaviour, specified by a NEW failing pytest file written by the planner (the strong model), not by prose;
- 1-3 files the coder may change and up to 3 more to read, inlined into the prompt so it needs no exploring;
- a size estimate (`max_lines`) that the result is measured against (growth is a cost, see docs/operations.md);
- accepted when its test passes with no new failures in the suite; the test file may not change; no model review
  (the test is the specification).

`build` turns an atom into a frozen change task on a clean repository: it commits the test (red: it must not pass yet),
measures the suite, and leaves the atom's own tests out of the tolerated failures, so the usual no-new-failures check
accepts the step only when they pass.
"""
import ast
import builtins
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import tempfile

from . import gpu_turn
from .taskinit import CHECK_SECONDS, PYTEST, RECIPE, base_outcomes

GUARD = Path(__file__).parent / 'recipes' / 'atom_guard.py'
MAX_ATOMS = 8
MAX_FILES = 3
MAX_READ = 3
MAX_TEST_CHARS = 16000  # 8000 refused a control-plane test built on its fixtures and cost a whole re-plan (2026-12-14)
INLINE_CHARS = 48000  # file text inlined into the prompt (about 12k tokens): the coder starts with what it needs
MAX_ATTEMPTS = 2
MAX_TURNS = 20
ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,40}')
MAX_UPDATES = 2
MAX_UPDATE_CHARS = 40000

PROMPT = """{behaviour}

The test file {test_path} (below) specifies this behaviour: it fails now and must pass when you are done. Do not change
it. Change only these files (create them if they do not exist): {files}. Keep the change small (about {max_lines}
lines); do not refactor or touch anything else. Target test command for reference: `{targeted}`. Use the check tool for verification.

--- {test_path} ---
{test_code}
{inlined}"""


def test_problem(code):
    """Diagnose broken fixtures before paying for a coder. Never execute the test here."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError) as error:
        return f'invalid test syntax: {error}'

    def diagnostic(node, reason):
        line = code.splitlines()[node.lineno-1].strip()
        return f'test line {node.lineno}: {reason}: {line[:160]}'

    # Conservative across scopes. Any possible binding suppresses the warning.
    bound = set(vars(builtins)) | {'__file__', '__cached__', '__annotations__'}
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            bound.add(node.asname or node.name.split('.')[0])
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler,
                               ast.MatchAs, ast.MatchStar)):
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping):
            bound.add(node.rest)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('exec','globals'):
            bound.add('*')
    if '*' not in bound:
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id not in bound and not node.value.id.startswith('__')):
                return diagnostic(node, f'missing import or binding for {node.value.id}')

    for block in ast.walk(tree):
        if not isinstance(block, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        literals = {}
        for statement in block.body:
            if isinstance(statement, ast.Assign):
                for name in statement.targets:
                    if isinstance(name, ast.Name):
                        literals[name.id] = statement.value
            if isinstance(statement, ast.Expr):
                call = statement.value
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == 'setswitchinterval' and isinstance(call.func.value, ast.Name)
                        and call.func.value.id == 'sys' and len(call.args)==1
                        and isinstance(call.args[0], ast.Constant) and call.args[0].value == 0):
                    return diagnostic(call, 'the Python thread switch interval must be strictly positive')
            if isinstance(statement, ast.Assert):
                for expr in ast.walk(statement.test):
                    if isinstance(expr, ast.Set):
                        for item in expr.elts:
                            value = literals.get(item.id) if isinstance(item, ast.Name) else item
                            if isinstance(value, (ast.Dict, ast.List, ast.Set)):
                                return diagnostic(expr, 'a set cannot contain a dict, list or set; compare values directly')
            if not isinstance(statement, (ast.Assign, ast.Assert)):
                literals.clear()
    return None


def check_atom(atom, repo=None):
    """None when ATOM is a well-formed atom (and, with REPO, its test file is new there); otherwise the problem."""
    if not isinstance(atom, dict):
        return 'an atom is a JSON object'
    if not isinstance(atom.get('id'), str) or not ID.fullmatch(atom['id']):
        return 'id: lowercase letters, digits, "_" and "-", at most 41 characters'
    behaviour = atom.get('behaviour')
    if not isinstance(behaviour, str) or not 10 <= len(behaviour.strip()) <= 800:
        return f'{atom["id"]}: behaviour must be 10-800 characters'
    test_path = atom.get('test_path')
    if not isinstance(test_path, str) or not relative(test_path) or not re.fullmatch(r'tests/(.+/)?test_[a-z0-9_]+\.py', test_path):
        return f'{atom["id"]}: test_path must be a new tests/.../test_*.py file'
    code = atom.get('test_code')
    if not isinstance(code, str) or 'def test' not in code or len(code) > MAX_TEST_CHARS:
        return f'{atom["id"]}: test_code must hold pytest test functions, at most {MAX_TEST_CHARS} characters'
    problem = test_problem(code)
    if problem:
        return f'{atom["id"]}: {problem}'
    for key, limit, least in (('files', MAX_FILES, 1), ('read', MAX_READ, 0)):
        value = atom.get(key, [])
        if not isinstance(value, list) or not least <= len(value) <= limit or not all(isinstance(p, str) and relative(p) for p in value):
            return f'{atom["id"]}: {key} must list {least}-{limit} relative paths'
    if test_path in atom['files'] or any(p.startswith('tests/') and p.endswith('.py') and PurePosixPath(p).name.startswith('test_')
                                         for p in atom['files']):
        return f'{atom["id"]}: the coder may not change test files; the atom\'s test is fixed'
    if type(atom.get('max_lines')) is not int or not 1 <= atom['max_lines'] <= 400:
        return f'{atom["id"]}: max_lines must be an integer 1-400'
    updates = atom.get('update_tests', {})
    if not isinstance(updates, dict) or len(updates) > MAX_UPDATES or not all(
            isinstance(p, str) and relative(p) and p.startswith('tests/') and p.endswith('.py') and p != test_path
            and isinstance(c, str) and len(c) <= MAX_UPDATE_CHARS for p, c in updates.items()):
        return (f'{atom["id"]}: update_tests maps at most {MAX_UPDATES} existing tests/ files to their full new content '
                f'(at most {MAX_UPDATE_CHARS} characters each)')
    if repo is not None and any(not (Path(repo) / p).is_file() for p in updates):
        return f'{atom["id"]}: update_tests names a file that does not exist'
    if repo is not None and (Path(repo) / test_path).exists():
        return f'{atom["id"]}: {test_path} exists already; an atom adds a new test file'
    return None


def check_atoms(answer, repo=None):
    atoms = answer.get('atoms') if isinstance(answer, dict) else None
    if not isinstance(atoms, list) or not 1 <= len(atoms) <= MAX_ATOMS:
        return f'"atoms" must be a list of 1-{MAX_ATOMS} atoms'
    ids, paths = set(), set()
    for atom in atoms:
        problem = check_atom(atom, repo)
        if problem:
            return problem
        if atom['id'] in ids or atom['test_path'] in paths:
            return f'{atom["id"]}: ids and test paths must be unique'
        ids.add(atom['id'])
        paths.add(atom['test_path'])
    return None


def relative(path):
    parts = PurePosixPath(path).parts
    return bool(parts) and not PurePosixPath(path).is_absolute() and '..' not in parts and '.git' not in parts and len(path) <= 200


def module_of(test_path):
    return test_path[:-3].replace('/', '.')


def own(key, test_path):
    """True when a junit key (classname::name) belongs to the atom's test file, collection errors included."""
    module = module_of(test_path)
    classname, _, name = key.partition('::')
    return classname == module or classname.startswith(module + '.') or name == module or test_path in key


def inline(repo, atom):
    parts, used = [], 0
    for path in [*atom['files'], *atom.get('read', [])]:
        target = Path(repo) / path
        if not target.is_file():
            parts.append(f'\n--- {path} (does not exist yet) ---')
            continue
        text = target.read_text(errors='replace')
        room = INLINE_CHARS - used
        if room <= 0:
            parts.append(f'\n--- {path} (not shown: read it yourself) ---')
            continue
        if len(text) > room:
            text = text[:room] + f'\n... (cut at {room} characters: read the rest yourself)'
        used += len(text)
        parts.append(f'\n--- {path} ---\n{text}')
    return ''.join(parts)


def build(repo, atom, out, sandbox, *, pytest_args='tests', env=()):
    """Write OUT/task.json and OUT/acceptance for ATOM on REPO (clean; the atom's test is committed there). Raises
    ValueError when the atom is malformed, its test already passes or collects nothing."""
    repo, out = Path(repo).resolve(), Path(out).resolve()
    problem = check_atom(atom, repo)
    if problem:
        raise ValueError(problem)
    if out.exists():
        raise ValueError(f'{out} already exists; choose a new task directory')
    if subprocess.run(['git', '-C', str(repo), 'status', '--porcelain'], check=True, capture_output=True, text=True).stdout.strip():
        raise ValueError('Repository must be clean; commit the intended base first')
    prefix = ['env', *env] if env else []
    test = repo / atom['test_path']
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text(atom['test_code'] if atom['test_code'].endswith('\n') else atom['test_code'] + '\n')
    for path, content in atom.get('update_tests', {}).items():  # the planner's update of tests the behaviour supersedes
        (repo / path).write_text(content if content.endswith('\n') else content + '\n')
    specification = [atom['test_path'], *atom.get('update_tests', {})]
    try:
        gpu_turn.step_aside()  # the tests run on the CPU
        red = red_run(repo, sandbox, [*prefix, *PYTEST, atom['test_path']])
        if red['exit_code'] == 0:
            raise ValueError(f'{atom["id"]}: its test passes before any change, so it specifies nothing new')
        if red['exit_code'] == 5:
            raise ValueError(f'{atom["id"]}: its test collects no tests')
        subprocess.run(['git', '-C', str(repo), 'add', *specification], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=gflo', '-c', 'user.email=gflo@local', 'commit', '-q', '-m',
                        f'atom test: {atom["id"]}'], check=True, capture_output=True)
    except BaseException:
        test.unlink(missing_ok=True)
        subprocess.run(['git', '-C', str(repo), 'checkout', '-q', '--', *atom.get('update_tests', {})], capture_output=True)
        raise
    # a red test that fails at import (the function it tests does not exist yet) would stop the whole session at
    # collection, and the base would measure nothing else
    outcomes, seconds = base_outcomes(sandbox, repo, [*prefix, *PYTEST, '--continue-on-collection-errors', *shlex.split(pytest_args)])
    if seconds > 0.8 * CHECK_SECONDS:
        raise ValueError(f'The suite took {seconds:.0f} s; acceptance allows {CHECK_SECONDS} s per run')
    mine = sorted(key for key in outcomes if any(own(key, path) for path in specification))
    tolerated = sorted(key for key, outcome in outcomes.items() if outcome != 'passed' and key not in mine)
    acceptance = out / 'acceptance'
    acceptance.mkdir(parents=True)
    shutil.copy2(RECIPE, acceptance / 'check.py')
    shutil.copy2(GUARD, acceptance / 'guard.py')
    (acceptance / 'baseline_failures.json').write_text(json.dumps(tolerated, indent=1) + '\n')
    (acceptance / 'atom.json').write_text(json.dumps({'files': {path: hashlib.sha256((repo / path).read_bytes()).hexdigest()
                                                                for path in specification}}) + '\n')
    targeted = shlex.join([*prefix, *PYTEST, *specification])
    objective = PROMPT.format(behaviour=atom['behaviour'].strip(), test_path=atom['test_path'], files=', '.join(atom['files']),
                              max_lines=atom['max_lines'], targeted=targeted, test_code=test.read_text(), inlined=inline(repo, atom))
    task = {'repo': str(repo), 'acceptance': 'acceptance', 'profile': 'python-project', 'objective': objective,
            'checks': [['python', '/acceptance/guard.py'],
                       [*prefix, 'python', '/acceptance/check.py', *PYTEST[3:], *shlex.split(pytest_args)]],
            'test_command': [*prefix, *PYTEST, *specification], 'max_attempts': MAX_ATTEMPTS, 'max_turns': MAX_TURNS,
            'review_required': False,
            'atom_read': atom.get('read', []),
            'atom': {key: atom[key] for key in ('id', 'test_path', 'files', 'max_lines')}}
    if atom.get('handoff'):
        task['handoff'] = atom['handoff']
    (out / 'task.json').write_text(json.dumps(task, indent=1) + '\n')
    return {'task': str(out / 'task.json'), 'tests': len(outcomes), 'atom_tests': len(mine),
            'failing_on_base': sum(o == 'failed' for k, o in outcomes.items() if k not in mine), 'base_seconds': round(seconds)}


def red_run(repo, sandbox, command):
    """COMMAND on a copy of REPO's working tree (the atom's test included, not yet committed)."""
    with tempfile.TemporaryDirectory(prefix='gflo-atom-') as directory:
        workspace = Path(directory) / 'workspace'
        shutil.copytree(repo, workspace, ignore=shutil.ignore_patterns('.git'))
        try:
            return sandbox.execute(workspace, command, timeout=CHECK_SECONDS)
        finally:
            sandbox.cleanup(workspace)


def growth(repo, base, head):
    """Lines added and removed between two commits, tests apart: the size a change gave the code base."""
    numstat = subprocess.run(['git', '-C', str(repo), 'diff', '--numstat', base, head], check=True, capture_output=True,
                             text=True).stdout
    total = {'code_added': 0, 'code_removed': 0, 'test_added': 0, 'test_removed': 0}
    for line in numstat.splitlines():
        added, removed, path = line.split('\t', 2)
        if added == '-':
            continue
        kind = 'test' if path.startswith('tests/') or PurePosixPath(path).name.startswith('test_') else 'code'
        total[kind + '_added'] += int(added)
        total[kind + '_removed'] += int(removed)
    return total


PLAN = """You plan a change for a small local coding model (a 35B model: reliable on one clear, small task with the
relevant code in front of it; unreliable when it must explore, diagnose or keep many files in mind). You are the
architect: read the repository (read-only; you may run its tests if the environment allows), decide the design, find
causes yourself, and hand the coder only atoms.

An atom is one behaviour the coder can finish in a few edits:
- "test_code": a NEW pytest file that FAILS on the code as it is now and PASSES once the behaviour exists. Test through
  public functions or the app the way the existing tests do (reuse their fixtures and fakes); offline, deterministic,
  each test well under 30 seconds. The coder's sandbox has no network and cannot start a browser: never test through
  Playwright or a real browser (a browser test can never pass there); test pages through the app's test client. The
  test is the whole specification: precise asserts, no prose requirements left out.
- "files": the 1-3 files the coder may change (existing or new; never test files), "read": up to 3 more it should read.
- "behaviour": 1-3 sentences: what to make true, naming the functions and where they live.
- "max_lines": your honest estimate of the lines the change needs.
- "update_tests" (optional): when the behaviour supersedes what existing tests assert, {path: full new content} for at
  most 2 existing test files; the coder cannot change tests, so the specification's update is yours.

Keep the code base small: reuse what exists, prefer the simplest design that passes, and when the goal allows, let an
atom delete or replace code rather than add beside it. Do not plan atoms for work the code already does (its test would
pass now). Order atoms so each builds on the ones before; 1-%d atoms; leave out what cannot be specified by a test (say
so in "not_covered"). Answer with one JSON object only:
{"atoms": [{"id", "behaviour", "test_path": "tests/atoms/test_<id>.py", "test_code", "files", "read", "max_lines", "update_tests"}],
 "not_covered": [short strings]}""" % MAX_ATOMS


def parse_plan(text):
    """The JSON object in a planner's last message (a fenced block or the whole text)."""
    fenced = re.findall(r'```(?:json)?\s*(\{.*?\})\s*```', text, re.S)
    for candidate in [*fenced[::-1], text.strip()]:
        try:
            value = json.loads(candidate)
        except ValueError:
            start, end = candidate.find('{'), candidate.rfind('}')
            try:
                value = json.loads(candidate[start:end + 1]) if start >= 0 < end else None
            except ValueError:
                value = None
        if isinstance(value, dict):
            return value
    raise ValueError('no JSON object in the planner\'s answer')


def queue_spec(plan, repo, *, pytest_args='tests', env=()):
    """A change-queue spec (gflo queue run) whose steps are the plan's atoms."""
    return {'repo': str(repo), 'pytest_args': pytest_args, 'env': list(env),
            'steps': [{'id': atom['id'], 'objective': atom['behaviour'], 'atom': atom} for atom in plan['atoms']]}
