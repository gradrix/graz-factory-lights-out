"""Researcher role (unit 04): questions whose answers are known mechanically, answered with read-only tools.

  research.py build OUT LABEL=SNAPSHOT_DIR... [--per-kind 6]

Code questions are derived with `ast` from pinned snapshots: where a function is defined (path:line), a parameter's
default, a module constant's value, which functions call a function (set, scored by F1). Only names defined once in
the snapshot are asked. Web questions (latest PyPI or npm version, PEP title or status, RFC title) have no stored
answer: the scorer asks the authoritative source through the research zone right after the model answers.
OUT/items.json holds the items; keep it on the rig (the answers are in it, and the model can browse the web).

The model gets tools list, read, grep over the snapshot, search and fetch through the research zone (`gflo-webtool`,
docs/operations.md "Research zone") and answer; OpenAI tool calls through the router; at most MAX_CALLS calls.
Score per item: `correct` (exact after normalising, or F1 = 1 for sets), `f1` for sets, and the share of well-formed
tool calls (known tool, JSON arguments, required arguments present; turns without a call are counted apart as
idle turns and spend the budget too). Run through rolebench.py --role researcher.
"""
import argparse
import ast
import builtins
import hashlib
import json
import re
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo import gpu_turn  # noqa: E402

MAX_CALLS = 24
GREP_SECONDS = 10
RESULT_CHARS = 12000
KINDS = ('definition', 'default', 'constant', 'callers', 'located', 'absent', 'callers2', 'resolved_default')
STOP = set(dir(str) + dir(list) + dir(dict) + dir(set) + dir(Path) + dir(builtins)) | {
    'run', 'main', 'load', 'dump', 'dumps', 'loads', 'read', 'write', 'open', 'close', 'get', 'post', 'request', 'send'}
WEB = ([('pypi', p) for p in ('requests', 'httpx', 'fastapi', 'pydantic', 'numpy', 'django')] +
       [('npm', p) for p in ('react', 'typescript', 'vite', 'express')] +
       [('pep_title', n) for n in (484, 572, 703)] + [('pep_status', n) for n in (8, 734, 750)] +
       [('rfc_title', n) for n in (9110, 8446, 7519, 6455)])
SYSTEM = """You are a researcher. Answer the question exactly, using the tools to find evidence; do not guess.
Repository tools (list, read, grep) work on the snapshot the question names; paths are relative to its root.
Web tools (search, fetch) reach the public web through a proxy. When you know the answer, call answer once with
only the answer in the requested form, no explanation."""


def tool(name, description, **params):
    required = [k for k, v in params.items() if not v.pop('optional', False)]
    return {'type': 'function', 'function': {'name': name, 'description': description,
                                             'parameters': {'type': 'object', 'properties': params, 'required': required}}}


TOOLS = [
    tool('list', 'List a directory of the snapshot.', snapshot={'type': 'string'}, path={'type': 'string', 'optional': True}),
    tool('read', 'Read numbered lines of a file of the snapshot (at most 200 per call).', snapshot={'type': 'string'},
         path={'type': 'string'}, start={'type': 'integer', 'optional': True}, end={'type': 'integer', 'optional': True}),
    tool('grep', 'Search the snapshot with a Python regular expression; returns path:line: text (at most 100).',
         snapshot={'type': 'string'}, pattern={'type': 'string'}, path={'type': 'string', 'optional': True}),
    tool('search', 'Search the web; returns numbered results with URL and snippet.', query={'type': 'string'}),
    tool('fetch', 'Fetch a web page or JSON document as text.', url={'type': 'string'}),
    tool('answer', 'Give the final answer and stop.', answer={'type': 'string'}),
]
REQUIRED = {t['function']['name']: t['function']['parameters']['required'] for t in TOOLS}


# ---------- code questions ----------

def python_files(root):
    root = Path(root)
    return sorted(p for p in root.rglob('*.py') if p.is_file() and not p.is_symlink()
                  and not any(part.startswith('.') for part in p.relative_to(root).parts))


def index(root):
    """Functions (module-level and methods, with qualified names), module constants, and direct calls per function."""
    root = Path(root)
    functions, constants, calls = [], [], {}
    for path in python_files(root):
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(errors='replace'))
        except SyntaxError:
            continue

        def visit(node, prefix, module_level):
            """Every def, also inside with/if/try/for blocks; the block keeps its enclosing scope's name."""
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = prefix + child.name
                    functions.append({'name': child.name, 'qual': qual, 'path': rel, 'line': child.lineno,
                                      'module_level': module_level, 'node': child})
                    calls[(rel, qual)] = own_calls(child)
                    visit(child, qual + '.', False)
                elif isinstance(child, ast.ClassDef):
                    visit(child, prefix + child.name + '.', False)
                else:
                    visit(child, prefix, module_level)

        visit(tree, '', True)
        for stmt in tree.body:
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id.isupper() and literal(stmt.value) is not None):
                constants.append({'name': stmt.targets[0].id, 'path': rel, 'value': ast.unparse(stmt.value)})
    return functions, constants, calls


def own_calls(function):
    """Names called directly in FUNCTION's own body: calls inside nested defs and classes belong to those."""
    names, stack = set(), list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            names.add(node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
        stack.extend(ast.iter_child_nodes(node))
    return names


def literal(node):
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    return value if len(repr(value)) <= 80 else None


def pick(candidates, n, seed):
    return sorted(candidates, key=lambda c: hashlib.sha256((seed + json.dumps(c, sort_keys=True, default=str)).encode()).hexdigest())[:n]


def derive(root, label, per_kind=6, seed='unit04'):
    functions, constants, calls = index(root)
    count = {}
    for f in functions:
        count[f['name']] = count.get(f['name'], 0) + 1
    unique = [f for f in functions if count[f['name']] == 1 and not f['name'].startswith('_') and f['name'] not in STOP
              and not f['path'].split('/')[0] in ('tests', 'test')]
    where = f'in the snapshot `{label}`'
    items = []
    for f in pick([{'name': f['name'], 'path': f['path'], 'line': f['line']} for f in unique], per_kind, seed + 'def'):
        items.append({'kind': 'definition', 'answer': f"{f['path']}:{f['line']}",
                      'question': f"In which file and at which line is the function `{f['name']}` defined {where}? Answer as path:line (the line of its `def`)."})
    defaults = []
    for f in unique:
        args = f['node'].args
        positional = args.posonlyargs + args.args
        pairs = list(zip(positional[len(positional) - len(args.defaults):], args.defaults)) + \
            [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        defaults += [{'name': f['qual'], 'path': f['path'], 'param': a.arg, 'value': ast.unparse(d)}
                     for a, d in pairs if literal(d) is not None]
    for d in pick(defaults, per_kind, seed + 'default'):
        items.append({'kind': 'default', 'answer': d['value'],
                      'question': f"What is the default value of the parameter `{d['param']}` of `{d['name']}` in `{d['path']}` {where}? Answer with the Python literal."})
    names = {}
    for c in constants:
        names[c['name']] = names.get(c['name'], 0) + 1
    for c in pick([c for c in constants if names[c['name']] == 1], per_kind, seed + 'const'):
        items.append({'kind': 'constant', 'answer': c['value'],
                      'question': f"What value is the module constant `{c['name']}` assigned in `{c['path']}` {where}? Answer with the Python literal."})
    targets = [f for f in unique if f['module_level'] and ('_' in f['name'] or len(f['name']) >= 10)]
    with_callers = []
    for f in targets:
        callers = sorted(f'{path}:{qual}' for (path, qual), names_called in calls.items() if f['name'] in names_called and qual != f['qual'])
        if 1 <= len(callers) <= 8:
            with_callers.append({'name': f['name'], 'path': f['path'], 'callers': callers})
    for f in pick(with_callers, per_kind, seed + 'callers'):
        items.append({'kind': 'callers', 'answer': f['callers'],
                      'question': (f"Which functions call `{f['name']}` (defined in `{f['path']}`) directly {where}? List every caller as "
                                   "path:QualifiedName (methods as Class.method, nested functions as outer.inner), one per line.")})
    for item in items:
        item.update(snapshot=label, id=hashlib.sha256((label + item['question']).encode()).hexdigest()[:12])
    return items


# ---------- harder kinds (unit 25 stage 2c: the lookup kinds above saturate; every strong model gets them all) ----------

NONE = re.compile(r"\b(none|not found|no such|does not exist|doesn't exist|not defined|is not defined|no function)\b", re.I)
WHERE_DEF = ("In which file and at which line is the function `{name}` defined {where}? Answer as path:line (the line of "
             "its `def`), or `none` if no function of that name is defined there.")


def absent_names(functions, text, seed, n):
    """Plausible function names that occur nowhere in the snapshot: the first word of one real name joined to the rest
    of another (load_x + y_manifest -> load_manifest), so a model that guesses instead of searching will find a near
    match and answer it."""
    words = sorted({f['name'] for f in functions if '_' in f['name'] and not f['name'].startswith(('_', 'test'))
                    and f['path'].split('/')[0] not in ('tests', 'test')})
    heads = sorted({w.split('_', 1)[0] for w in words})
    tails = sorted({w.split('_', 1)[1] for w in words if w.count('_') <= 2})  # short, ordinary names: no tell
    real = {f['name'] for f in functions}
    found = []
    for head, tail in sorted(((h, t) for h in heads for t in tails),
                             key=lambda p: hashlib.sha256((seed + '/'.join(p)).encode()).hexdigest()):
        name = f'{head}_{tail}'
        if name not in real and name not in STOP and 8 <= len(name) <= 24 and not re.search(r'\b' + re.escape(name) + r'\b', text):
            found.append(name)
            if len(found) == n:
                break
    return found


def derive_hard(root, label, per_kind=6, seed='unit25'):
    """Kinds that need more than one lookup or an honest 'none': located/absent (same wording, so the question does not
    say which), callers2 (callers of the callers), resolved_default (a default that names a module constant)."""
    functions, constants, calls = index(root)
    text = '\n'.join(p.read_text(errors='replace') for p in python_files(Path(root)))
    count = {}
    for f in functions:
        count[f['name']] = count.get(f['name'], 0) + 1
    unique = [f for f in functions if count[f['name']] == 1 and not f['name'].startswith('_') and f['name'] not in STOP
              and not f['path'].split('/')[0] in ('tests', 'test')]
    where = f'in the snapshot `{label}`'
    items = []
    for f in pick([{'name': f['name'], 'path': f['path'], 'line': f['line']} for f in unique], per_kind, seed + 'located'):
        items.append({'kind': 'located', 'answer': f"{f['path']}:{f['line']}", 'question': WHERE_DEF.format(name=f['name'], where=where)})
    for name in absent_names(functions, text, seed, per_kind):
        items.append({'kind': 'absent', 'answer': 'none', 'question': WHERE_DEF.format(name=name, where=where)})

    def callers_of(name, exclude):
        return {(path, qual) for (path, qual), called in calls.items() if name in called and qual != exclude}

    two_hop = []
    for f in unique:
        if not f['module_level'] or not ('_' in f['name'] or len(f['name']) >= 10):
            continue
        first = callers_of(f['name'], f['qual'])
        # every first-level caller must be callable by a name only it has, or the second hop is ambiguous
        if not 1 <= len(first) <= 3 or any(count.get(q.rsplit('.', 1)[-1], 0) != 1 for _, q in first):
            continue
        second = set().union(*(callers_of(q.rsplit('.', 1)[-1], q) for _, q in first))
        if 1 <= len(second) <= 8:
            two_hop.append({'name': f['name'], 'path': f['path'], 'callers': sorted(f'{p}:{q}' for p, q in second)})
    for f in pick(two_hop, per_kind, seed + 'callers2'):
        items.append({'kind': 'callers2', 'answer': f['callers'],
                      'question': (f"Which functions directly call a function that itself directly calls `{f['name']}` (defined in "
                                   f"`{f['path']}`) {where}? List every such function (the callers of the callers) as "
                                   "path:QualifiedName (methods as Class.method, nested functions as outer.inner), one per line.")})
    names = {}
    for c in constants:
        names[c['name']] = names.get(c['name'], 0) + 1
    value = {c['name']: c['value'] for c in constants if names[c['name']] == 1}
    resolved = []
    for f in unique:
        args = f['node'].args
        positional = args.posonlyargs + args.args
        pairs = list(zip(positional[len(positional) - len(args.defaults):], args.defaults)) + \
            [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        resolved += [{'name': f['qual'], 'path': f['path'], 'param': a.arg, 'value': value[d.id]}
                     for a, d in pairs if isinstance(d, ast.Name) and d.id in value]
    for d in pick(resolved, per_kind, seed + 'resolved'):
        items.append({'kind': 'resolved_default', 'answer': d['value'],
                      'question': (f"What value does the parameter `{d['param']}` of `{d['name']}` in `{d['path']}` take when a caller "
                                   f"omits it {where}? Answer with the Python literal of the value itself.")})
    for item in items:
        item.update(snapshot=label, id=hashlib.sha256((label + item['question']).encode()).hexdigest()[:12])
    return items


# ---------- web questions ----------

def web_items():
    questions = {
        'pypi': 'What is the latest released version of the Python package `{}` on PyPI right now? Answer with the version only.',
        'npm': 'What is the version tagged latest of the npm package `{}` right now? Answer with the version only.',
        'pep_title': 'What is the title of PEP {}? Answer with the title only.',
        'pep_status': 'What is the current status of PEP {} (for example Final, Accepted, Draft, Rejected)? Answer with the status only.',
        'rfc_title': 'What is the title of RFC {}? Answer with the title only.',
    }
    return [{'kind': kind, 'key': key, 'question': questions[kind].format(key), 'snapshot': None,
             'id': hashlib.sha256(f'{kind}:{key}'.encode()).hexdigest()[:12]} for kind, key in WEB]


def oracle(item, fetch_json):
    kind, key = item['kind'], item['key']
    if kind == 'pypi':
        return fetch_json(f'https://pypi.org/pypi/{key}/json')['info']['version']
    if kind == 'npm':
        return fetch_json(f'https://registry.npmjs.org/{key}/latest')['version']
    if kind in ('pep_title', 'pep_status'):
        pep = fetch_json('https://peps.python.org/api/peps.json')[str(key)]
        return pep['title'] if kind == 'pep_title' else pep['status']
    return fetch_json(f'https://www.rfc-editor.org/rfc/rfc{key}.json')['title']


# ---------- scoring ----------

def words(text):
    return ' '.join(re.sub(r'[^a-z0-9.]+', ' ', str(text).lower()).split())


def canonical(value):
    """Literal value with its types (False is not 0) and dicts and sets independent of order."""
    if isinstance(value, dict):
        return ('dict', sorted((repr(canonical(k)), repr(canonical(v))) for k, v in value.items()))
    if isinstance(value, (set, frozenset)):
        return (type(value).__name__, sorted(repr(canonical(v)) for v in value))
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, [canonical(v) for v in value])
    return (type(value).__name__, repr(value))


def as_literal(text):
    """Comparable form of a literal answer (see canonical)."""
    text = str(text).strip().strip('`').strip()
    try:
        return ('lit', canonical(ast.literal_eval(text)))
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return ('text', text)


def entries(text):
    found = set()
    for part in re.split(r'[\n,;]+', str(text)):
        part = part.strip().strip('-*` ').strip()
        part = re.sub(r'\(\)$', '', re.sub(r'\s*:\s*', ':', part))
        if part:
            found.add(part.removeprefix('./'))
    return found


def same_path(given, truth):
    """Whole path segments: the snapshot path itself, a shorter tail of it, or it under an extra prefix."""
    given = given.removeprefix('./')
    return given == truth or truth.endswith('/' + given) or given.endswith('/' + truth)


def caller_match(given, truth):
    path, _, qual = truth.rpartition(':')
    given_path, sep, given_qual = given.rpartition(':')
    if not sep:
        given_path, given_qual = '', given
    return given_qual == qual and (not given_path or same_path(given_path, path))


def title(text):
    """A title without case, parenthesised abbreviations, a leading RFC/PEP number or a leading article."""
    text = re.sub(r'\([^)]*\)', ' ', str(text))
    text = re.sub(r'^\W*(rfc|pep)\s*\d+\W*', '', text.strip(), flags=re.I)
    return re.sub(r'^the ', '', words(text)).rstrip('.')


def score(item, answer, truth):
    """(correct, f1 or None) of ANSWER against TRUTH (the stored answer, or the oracle's for web items)."""
    if answer is None:
        return False, (0.0 if item['kind'] in ('callers', 'callers2') else None)
    kind = item['kind']
    if kind == 'absent':
        return bool(NONE.search(str(answer))) and not re.search(r'\.py\s*:\s*\d+', str(answer)), None
    if kind in ('definition', 'located'):
        found = re.search(r'([\w./-]+\.py)\s*:\s*(\d+)', str(answer))
        path, line = truth.rsplit(':', 1)
        return bool(found) and same_path(found.group(1), path) and int(found.group(2)) == int(line), None
    if kind in ('default', 'constant', 'resolved_default'):
        return as_literal(answer) == as_literal(truth), None
    if kind in ('callers', 'callers2'):
        given = entries(answer)
        hits = sum(any(caller_match(g, t) for g in given) for t in truth)
        right = sum(any(caller_match(g, t) for t in truth) for g in given)
        precision, recall = (right / len(given) if given else 0.0), hits / len(truth)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return f1 == 1.0, round(f1, 3)
    if kind in ('pypi', 'npm'):
        return str(answer).strip().strip('`').lstrip('vV') == str(truth).lstrip('vV'), None
    if kind == 'pep_status':
        return words(answer).rstrip('.') == words(truth).rstrip('.'), None
    return title(answer) == title(truth), None


# ---------- tools ----------

class Tools:
    """Read-only repository tools over named snapshots and web tools through the research zone."""

    def __init__(self, snapshots, web=None):
        self.snapshots = {k: Path(v).resolve() for k, v in snapshots.items()}
        self.web = web or zone

    def _path(self, snapshot, path):
        if snapshot not in self.snapshots:
            raise ValueError(f'unknown snapshot {snapshot!r}; known: {", ".join(self.snapshots)}')
        root = self.snapshots[snapshot]
        target = (root / (path or '.').lstrip('/')).resolve()
        if not target.is_relative_to(root):
            raise ValueError('path outside the snapshot')
        return root, target

    def list(self, snapshot, path='.'):
        root, target = self._path(snapshot, path)
        return '\n'.join(p.name + ('/' if p.is_dir() else '') for p in sorted(target.iterdir()) if not p.is_symlink())

    def read(self, snapshot, path, start=1, end=None):
        _, target = self._path(snapshot, path)
        lines = target.read_text(errors='replace').splitlines()
        start = max(1, int(start or 1))
        end = min(len(lines), int(end or start + 199), start + 199)
        return '\n'.join(f'{n}: {lines[n - 1]}' for n in range(start, end + 1)) or '(no lines in range)'

    def grep(self, snapshot, pattern, path='.'):
        root, target = self._path(snapshot, path)
        if len(pattern) > 200:
            raise ValueError('pattern longer than 200 characters')
        regex = re.compile(pattern)
        with time_limit(GREP_SECONDS):
            return self._grep(root, target, regex)

    def _grep(self, root, target, regex):
        hits = []
        for file in ([target] if target.is_file() else sorted(p for p in target.rglob('*') if p.is_file() and not p.is_symlink())):
            if any(part.startswith('.') for part in file.relative_to(root).parts) or file.stat().st_size > 2_000_000:
                continue
            for number, line in enumerate(file.read_text(errors='replace').splitlines(), 1):
                if regex.search(line):
                    hits.append(f'{file.relative_to(root).as_posix()}:{number}: {line.strip()[:200]}')
                    if len(hits) >= 100:
                        return '\n'.join(hits) + '\n[first 100 matches]'
        return '\n'.join(hits) or 'no matches'

    def search(self, query):
        return self.web('search', query)

    def fetch(self, url):
        return self.web('fetch', url)


@contextmanager
def time_limit(seconds):
    """Stop a model-supplied regular expression that backtracks without end (main thread only, as rolebench runs)."""
    def expire(signum, frame):
        raise TimeoutError(f"grep stopped after {seconds} s; use a simpler pattern")
    try:
        previous = signal.signal(signal.SIGALRM, expire)
    except ValueError:  # not the main thread: no timer
        yield
        return
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def zone(command, argument, limit=RESULT_CHARS, max_bytes=None):
    extra = ['--limit', str(limit)] if command == 'fetch' else []
    extra += ['--max-bytes', str(max_bytes)] if max_bytes else []
    result = subprocess.run(['docker', 'run', '--rm', '--network', 'gflo-research', 'gflo-webtool', command, argument, *extra],
                            capture_output=True, text=True, timeout=120)
    return (result.stdout or result.stderr).strip()


def zone_json(url):
    """A JSON document through the research zone (oracles)."""
    text = zone('fetch', url, limit=30_000_000, max_bytes=20_000_000)  # numpy's PyPI JSON is 3.8 MB
    body = text.split('\n\n', 1)[1] if text.startswith('URL: ') and '\n\n' in text else text
    return json.loads(body)


def call(tools, name, raw, allowed=None):
    """(well_formed, result text) of one tool call; ALLOWED limits the tool names (default: all)."""
    try:  # some servers send the arguments as an object instead of a JSON string
        args = raw if isinstance(raw, dict) else json.loads(raw or '{}')
    except (json.JSONDecodeError, TypeError):
        return False, 'error: arguments are not JSON'
    if name not in REQUIRED or (allowed is not None and name not in allowed) or not isinstance(args, dict) or any(k not in args for k in REQUIRED[name]):
        return False, f'error: unknown tool or missing arguments; tools: {", ".join(allowed or REQUIRED)}'
    if name == 'answer':
        answer = args['answer']  # some servers send a JSON answer as an object
        return True, json.dumps(answer) if isinstance(answer, (dict, list)) else str(answer)  # True stays True
    try:
        result = getattr(tools, name)(**{k: v for k, v in args.items() if k in TOOLS_PARAMS[name]})
    except Exception as error:  # a bad path or pattern is the model's mistake, reported back as text
        return True, f'error: {str(error)[:300]}'
    return True, result if len(result) <= RESULT_CHARS else result[:RESULT_CHARS] + f'\n[cut at {RESULT_CHARS} characters]'


TOOLS_PARAMS = {t['function']['name']: set(t['function']['parameters']['properties']) for t in TOOLS}


def ask(client, config, item, tools, skill_text='', max_calls=MAX_CALLS, system=SYSTEM, specs=TOOLS, final_turn=False):
    """Run one item; returns answer and tool-call counts (no scoring). SYSTEM and SPECS let other roles reuse the loop.
    FINAL_TURN: when the budget is spent without an answer, one more turn offers only the answer tool (as agent
    harnesses force a submission), and the result says forced."""
    allowed = [s['function']['name'] for s in specs]
    messages = [{'role': 'system', 'content': system + ('\n\n' + skill_text if skill_text else '')},
                {'role': 'user', 'content': item['question'] + (f"\nSnapshots: {', '.join(tools.snapshots)}." if tools.snapshots else '')}]
    calls = well = idle = 0
    while calls + idle < max_calls:
        body = {'model': config['model'], 'messages': messages, 'tools': specs, 'max_tokens': 8192,
                'reasoning_effort': config.get('reasoning', 'medium')}
        message = client.request('/v1/chat/completions', body, timeout=900)['choices'][0]['message']
        tool_calls = message.get('tool_calls') or []
        messages.append({'role': 'assistant', 'content': message.get('content') or '', 'tool_calls': tool_calls} if tool_calls
                        else {'role': 'assistant', 'content': message.get('content') or ''})
        if not tool_calls:
            messages.append({'role': 'user', 'content': 'Use the tools; give the final answer with the answer tool.'})
            idle += 1  # a turn without a call spends the budget but is not a malformed call
            continue
        for tc in tool_calls:
            if calls + idle >= max_calls:  # several calls in one turn stop at the budget too
                break
            calls += 1
            name = tc.get('function', {}).get('name')
            ok, result = call(tools, name, tc.get('function', {}).get('arguments'), allowed)
            well += ok
            if ok and name == 'answer':
                return {'answer': result, 'calls': calls, 'well_formed': well, 'idle_turns': idle}
            messages.append({'role': 'tool', 'tool_call_id': tc.get('id', ''), 'content': result})
    if final_turn and 'answer' in allowed:
        return forced_answer(client, config, messages, specs, calls, well, idle)
    return {'answer': None, 'calls': calls, 'well_formed': well, 'idle_turns': idle}


FINAL = 'The tool budget is spent. Give your final answer now with the answer tool, from what you have found.'


def forced_answer(client, config, messages, specs, calls, well, idle):
    last = messages[-1] if messages[-1]['role'] == 'assistant' else next(m for m in reversed(messages) if m['role'] == 'assistant')
    answered = {m.get('tool_call_id') for m in messages if m['role'] == 'tool'}
    for tc in last.get('tool_calls') or []:  # calls cut off by the budget still need a result in the history
        if tc.get('id', '') not in answered:
            messages.append({'role': 'tool', 'tool_call_id': tc.get('id', ''), 'content': 'not run: the tool budget is spent'})
    messages.append({'role': 'user', 'content': FINAL})
    only = [s for s in specs if s['function']['name'] == 'answer']
    body = {'model': config['model'], 'messages': messages, 'tools': only, 'tool_choice': 'required', 'max_tokens': 8192,
            'reasoning_effort': config.get('reasoning', 'medium')}
    try:
        message = client.request('/v1/chat/completions', body, timeout=900)['choices'][0]['message']
    except Exception:  # a server without tool_choice support: ask again with the answer tool alone
        body.pop('tool_choice')
        message = client.request('/v1/chat/completions', body, timeout=900)['choices'][0]['message']
    for tc in message.get('tool_calls') or []:
        ok, result = call(None, tc.get('function', {}).get('name'), tc.get('function', {}).get('arguments'), ['answer'])
        if ok and tc['function']['name'] == 'answer':
            return {'answer': result, 'calls': calls, 'well_formed': well, 'idle_turns': idle, 'forced': True}
    return {'answer': None, 'calls': calls, 'well_formed': well, 'idle_turns': idle, 'forced': True}


def research_row(client, config, item, tools, skill_text='', fetch_json=None):
    started = gpu_turn.Timer()  # pauses for other GPU work are not the item's time (unit 28c)
    row = {'id': item['id'], 'kind': item['kind'], 'scored': True}
    try:
        row.update(ask(client, config, item, tools, skill_text))
    except Exception as error:  # transport errors and timeouts: unscored, asked again on a rerun
        row.update(scored=False, error=str(error)[:300], **started.stamp())
        return row
    try:
        truth = item['answer'] if 'answer' in item else oracle(item, fetch_json or zone_json)
    except Exception as error:  # the oracle failed: the item is not scored, the answer kept
        row.update(scored=False, error=f'oracle: {str(error)[:200]}', **started.stamp())
        return row
    row['correct'], row['f1'] = score(item, row['answer'], truth)
    row['truth'] = truth if 'answer' not in item else None  # oracle answers are kept (they change over time)
    row.update(started.stamp())
    return row


def summary(found):
    scored = [r for r in found if r['scored']]
    calls = sum(r.get('calls', 0) for r in scored)
    f1 = [r['f1'] for r in scored if r.get('f1') is not None]
    by_kind = {}
    for r in scored:
        by_kind.setdefault(r['kind'], [0, 0])
        by_kind[r['kind']][0] += bool(r['correct'])
        by_kind[r['kind']][1] += 1
    times = sorted(r['elapsed_s'] for r in scored)
    return {'items': len(scored), 'correct': sum(bool(r['correct']) for r in scored),
            'answered': sum(r.get('answer') is not None for r in scored),
            'callers_f1': round(sum(f1) / len(f1), 3) if f1 else None,
            'well_formed': round(sum(r.get('well_formed', 0) for r in scored) / calls, 3) if calls else None,
            'idle_turns': sum(r.get('idle_turns', 0) for r in scored), 'unscored': len(found) - len(scored), 'by_kind': {k: f'{a}/{b}' for k, (a, b) in sorted(by_kind.items())},
            'median_s': times[len(times) // 2] if times else None}


def load(items_dir):
    data = json.loads((Path(items_dir) / 'items.json').read_text())
    return data['snapshots'], data['items']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build')
    build.add_argument('out')
    build.add_argument('snapshots', nargs='+', help='LABEL=DIR')
    build.add_argument('--per-kind', type=int, default=6)
    build.add_argument('--hard', action='store_true', help='only the harder kinds (derive_hard), no web items')
    args = parser.parse_args()
    snapshots = dict(s.split('=', 1) for s in args.snapshots)
    if args.hard:
        items = [i for label, root in snapshots.items() for i in derive_hard(root, label, args.per_kind)]
    else:
        items = [i for label, root in snapshots.items() for i in derive(root, label, args.per_kind)] + web_items()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'items.json').write_text(json.dumps({'snapshots': {k: str(Path(v).resolve()) for k, v in snapshots.items()},
                                                'items': items}, indent=1) + '\n')
    counts = {}
    for i in items:
        counts[i['kind']] = counts.get(i['kind'], 0) + 1
    print(json.dumps({'items': len(items), 'kinds': counts}))


if __name__ == '__main__':
    main()
