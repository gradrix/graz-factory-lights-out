"""Orchestrator role (unit 05): plan the fix of a real issue; scored by whether the plan names the files and functions
the reference fix changed. This is a localization proxy for plan quality, labelled so in reports.

  plan.py build OUT SWEBENCH_DIR [--n 30] [--cache DIR]

Items come from SWE-bench Verified as Harbor downloads it (SWEBENCH_DIR/<instance>/tests/config.json: repo,
base_commit, patch, problem_statement, difficulty). `build` picks a fixed subset (sha order, seed unit05; two thirds
multi-file or rated 1 hour or more; at most a quarter from one repository), exports each repository at its base commit
to OUT/snap/<instance> (bare clones cached in --cache), derives the gold files and functions from the reference patch
and writes OUT/items.json. Keep OUT on the rig: it holds the gold answers.

Gold functions: the innermost function (qualified name, decorators included) around each removed or changed line of
the base version, and around each insertion point inside a function body; lines outside any function count for the
file only. Changed lines come from the base and fixed texts (the patch applied with git apply), not from the hunk
headers, whose line numbers can be off. Scores: file recall and precision, function recall and precision (listing
many names costs precision; a bare dunder such as __init__ matches no method).
The planner gets the issue, the researcher's read-only tools over its snapshot (list, read, grep; no web, so the
fix cannot be looked up) and ends with the answer tool holding a JSON plan. Run through rolebench.py --role orchestrator.
"""
import argparse
import ast
import difflib
import hashlib
import json
import re
import statistics
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo import gpu_turn  # noqa: E402

import research

SPECS = [t for t in research.TOOLS if t['function']['name'] in ('list', 'read', 'grep', 'answer')]
SYSTEM = """You are the orchestrator of a small software team. Plan how to fix the issue: explore the repository
snapshot with the tools (list, read, grep; paths relative to its root) until you know which files and functions must
change, then call answer once. The answer is JSON only:
{"steps": [{"goal": "what this step changes and why", "files": ["path/to/file.py"], "functions": ["Class.method", "function"]}]}
Order the steps as a developer would do them. Name only files and functions that must change (tests may be added
by the coder; do not list test files). Use existing qualified names; for a new function, name the function it goes into."""
LONG = ('1-4 hours', '>4 hours')


def patch_files(patch):
    return sorted(set(re.findall(r'^diff --git a/(\S+) b/\S+$', patch, re.M)))


def changed_lines(patch):
    """{path: base-version lines}: removed lines, and insertion points as half lines (old - 0.5), so an addition just
    after a function's last line is not credited to that function."""
    found, path, old, added_at = {}, None, 0, None
    for line in patch.splitlines():
        if line.startswith('diff --git '):
            path = re.match(r'diff --git a/(\S+) ', line).group(1)
            continue
        hunk = re.match(r'^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@', line)
        if hunk:
            old = int(hunk.group(1))
            continue
        if path is None or line.startswith(('---', '+++', 'index ', 'new file', 'deleted file', 'similarity', 'rename', '\\')):
            continue
        if line.startswith('-'):
            found.setdefault(path, set()).add(old)
            old += 1
        elif line.startswith('+'):
            found.setdefault(path, set()).add(old - 0.5)  # between two base lines: inside a function only if both are
        else:
            old += 1
    return found


def functions_at(source, lines):
    """Qualified names of the innermost functions containing LINES of SOURCE."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    spans = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])  # decorators belong to it
                spans.append((start, child.end_lineno, prefix + child.name))
                visit(child, prefix + child.name + '.')
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + '.')
            else:
                visit(child, prefix)

    visit(tree, '')
    found = set()
    for line in lines:
        inside = [s for s in spans if s[0] <= line <= s[1]]
        if inside:
            found.add(min(inside, key=lambda s: s[1] - s[0])[2])
    return found


def text_changes(base, new):
    """Changed base lines from the two texts (difflib): replaced or removed lines, and insertions as half lines."""
    found = set()
    for op, i1, i2, _, _ in difflib.SequenceMatcher(None, base.splitlines(), new.splitlines(), autojunk=False).get_opcodes():
        if op in ('replace', 'delete'):
            found |= set(range(i1 + 1, i2 + 1))
        elif op == 'insert':
            found.add(i1 + 0.5)
    return found


def gold(patch, read_base, read_patched=None):
    """(files, functions) of a reference patch; READ_BASE(path) and READ_PATCHED(path) give the base and fixed texts
    or None. With both texts the changed lines come from the texts, since a patch's stated line numbers can be off
    (git apply matches by context); otherwise from the hunk headers."""
    functions = set()
    by_header = changed_lines(patch)
    for path in patch_files(patch):
        source = read_base(path) if path.endswith('.py') else None
        if source is None:
            continue
        fixed = read_patched(path) if read_patched else None
        functions |= functions_at(source, text_changes(source, fixed) if fixed is not None else by_header.get(path, set()))
    return patch_files(patch), sorted(functions)


def select(configs, n, seed='unit05'):
    """A fixed subset: two thirds hard (multi-file or 1 hour or more), at most a quarter from one repository."""
    ordered = sorted(configs, key=lambda c: hashlib.sha256((seed + c['instance_id']).encode()).hexdigest())
    hard = [c for c in ordered if len(patch_files(c['patch'])) > 1 or c.get('difficulty') in LONG]
    easy = [c for c in ordered if c not in hard]
    chosen, per_repo, cap = [], {}, max(1, n // 4)
    for pool, want in ((hard, n - n // 3), (easy, n)):
        for c in pool:
            if len(chosen) >= want:
                break
            if per_repo.get(c['repo'], 0) < cap and c not in chosen:
                chosen.append(c)
                per_repo[c['repo']] = per_repo.get(c['repo'], 0) + 1
    return chosen


def question(config):
    return (f"Plan the fix for this issue in the repository snapshot `{config['instance_id']}` "
            f"({config['repo']} at {config['base_commit'][:10]}).\n\nIssue:\n{config['problem_statement'].strip()}")


# ---------- scoring ----------

def parse_plan(text):
    """The plan dict from the answer text (tolerates code fences and prose around the JSON), or None."""
    if text is None:
        return None
    start, end = str(text).find('{'), str(text).rfind('}')
    if start < 0 or end < start:
        return None
    try:
        plan = json.loads(str(text)[start:end + 1])
    except json.JSONDecodeError:
        return None
    steps = plan.get('steps') if isinstance(plan, dict) else None
    if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
        return None
    return steps


def as_list(value):
    return [str(v) for v in value] if isinstance(value, list) else ([str(value)] if value else [])


def function_match(given, truth):
    """A planned function names a gold one: the same qualified name, its tail (method without class), with or
    without a file prefix or call parentheses."""
    given = re.sub(r'\(.*\)$', '', given.strip().strip('`')).split('::')[-1]
    given = given.rpartition(':')[2] if '.py:' in given else given
    given = given.removeprefix('def ').strip()
    if re.fullmatch(r'__\w+__', given):  # a bare dunder (__init__) names no particular class
        return given == truth
    return bool(given) and (given == truth or truth.endswith('.' + given) or given.endswith('.' + truth))


def score(item, answer):
    """No plan (no answer at all, e.g. the budget ran out) and a malformed plan both score zero and are counted apart."""
    steps = parse_plan(answer) if answer is not None else None
    if steps is None:
        none = 0.0 if item['gold_functions'] else None
        return {'malformed': answer is not None, 'no_plan': answer is None, 'file_recall': 0.0, 'file_precision': 0.0, 'function_recall': none, 'function_precision': none,
                'steps': 0}
    files = sorted({f.strip().strip('`').removeprefix('./') for s in steps for f in as_list(s.get('files'))})
    functions = sorted({f for s in steps for f in as_list(s.get('functions'))})
    found = [g for g in item['gold_files'] if any(research.same_path(f, g) for f in files)]
    right = [f for f in files if any(research.same_path(f, g) for g in item['gold_files'])]
    hit = [g for g in item['gold_functions'] if any(function_match(f, g) for f in functions)]
    named = [f for f in functions if any(function_match(f, g) for g in item['gold_functions'])]
    return {'malformed': False, 'no_plan': False, 'file_recall': round(len(found) / len(item['gold_files']), 3),
            'file_precision': round(len(right) / len(files), 3) if files else 0.0,
            'function_recall': round(len(hit) / len(item['gold_functions']), 3) if item['gold_functions'] else None,
            'function_precision': (round(len(named) / len(functions), 3) if functions else 0.0) if item['gold_functions'] else None,
            'steps': len(steps)}


def plan_row(client, config, item, snapshot, skill_text=''):
    started = gpu_turn.Timer()  # pauses for other GPU work are not the item's time (unit 28c)
    row = {'id': item['id'], 'scored': True, 'gold_files': len(item['gold_files'])}
    try:
        result = research.ask(client, config, item, research.Tools({item['id']: snapshot}), skill_text,
                              system=SYSTEM, specs=SPECS, final_turn=True)
    except Exception as error:  # transport errors and timeouts: unscored, asked again on a rerun
        row.update(scored=False, error=str(error)[:300], **started.stamp())
        return row
    row.update(result)
    row.update(score(item, result['answer']))
    row.update(started.stamp())
    return row


def summary(found):
    scored = [r for r in found if r['scored']]
    mean = lambda key: round(statistics.mean(v), 3) if (v := [r[key] for r in scored if r.get(key) is not None]) else None
    calls = sum(r.get('calls', 0) for r in scored)
    times = sorted(r['elapsed_s'] for r in scored)
    return {'items': len(scored), 'file_recall': mean('file_recall'), 'file_precision': mean('file_precision'),
            'function_recall': mean('function_recall'), 'function_precision': mean('function_precision'),
            'function_items': sum(r.get('function_recall') is not None for r in scored), 'all_files': sum(r.get('file_recall') == 1.0 for r in scored),
            'median_steps': statistics.median([r['steps'] for r in scored]) if scored else None,
            'well_formed': round(sum(r.get('well_formed', 0) for r in scored) / calls, 3) if calls else None,
            'malformed': sum(bool(r.get('malformed')) for r in scored), 'no_plan': sum(bool(r.get('no_plan')) for r in scored),
            'forced': sum(bool(r.get('forced')) for r in scored), 'unscored': len(found) - len(scored),
            'median_s': times[len(times) // 2] if times else None}


def load(items_dir):
    data = json.loads((Path(items_dir) / 'items.json').read_text())
    return data['snapshots'], data['items']


# ---------- build (rig) ----------

def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def export(config, cache, target):
    bare = Path(cache) / (config['repo'].replace('/', '__') + '.git')
    if not bare.exists():
        git('clone', '--bare', '--quiet', f"https://github.com/{config['repo']}.git", str(bare))
    if not target.exists():
        target.mkdir(parents=True)
        archive = subprocess.run(['git', '--git-dir', str(bare), 'archive', config['base_commit']], check=True, capture_output=True)
        subprocess.run(['tar', '-x', '-C', str(target)], input=archive.stdout, check=True)


def patched_reader(patch, snapshot):
    """READ_PATCHED for gold(): applies PATCH with git apply to copies of the files it touches."""
    scratch = Path(tempfile.mkdtemp(prefix='gflo-plan-'))
    for path in patch_files(patch):
        if (Path(snapshot) / path).is_file():
            (scratch / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(Path(snapshot) / path, scratch / path)
    applied = subprocess.run(['git', 'apply', '-'], input=patch, text=True, cwd=scratch, capture_output=True)
    texts = {p: (scratch / p).read_text(errors='replace') if (scratch / p).is_file() else '' for p in patch_files(patch)}
    shutil.rmtree(scratch)
    if applied.returncode:
        print(f'  git apply failed ({applied.stderr.strip()[:200]}); using the hunk headers', flush=True)
        return None
    return texts.get


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build')
    build.add_argument('out')
    build.add_argument('swebench')
    build.add_argument('--n', type=int, default=30)
    build.add_argument('--cache', default=str(Path.home() / '.cache' / 'gflo-plan-repos'))
    args = parser.parse_args()
    out = Path(args.out)
    configs = [json.loads(p.read_text()) for p in sorted(Path(args.swebench).glob('*/tests/config.json'))]
    Path(args.cache).mkdir(parents=True, exist_ok=True)
    snapshots, items = {}, []
    for config in select(configs, args.n):
        target = out / 'snap' / config['instance_id']
        export(config, args.cache, target)

        def read_base(path, target=target):
            file = target / path
            return file.read_text(errors='replace') if file.is_file() else None
        files, functions = gold(config['patch'], read_base, patched_reader(config['patch'], target))
        snapshots[config['instance_id']] = str(target.resolve())
        items.append({'id': config['instance_id'], 'repo': config['repo'], 'difficulty': config.get('difficulty'),
                      'question': question(config), 'gold_files': files, 'gold_functions': functions})
        print(config['instance_id'], len(files), len(functions), flush=True)
    (out / 'items.json').write_text(json.dumps({'snapshots': snapshots, 'items': items}, indent=1) + '\n')
    print(json.dumps({'items': len(items), 'multi_file': sum(len(i['gold_files']) > 1 for i in items),
                      'repos': len({i['repo'] for i in items})}))


if __name__ == '__main__':
    main()
