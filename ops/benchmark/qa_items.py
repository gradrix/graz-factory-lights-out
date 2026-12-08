"""QA role items (unit 03): reference patches labelled correct, and one-site mutants of them labelled defective.

  qa_items.py build BENCH OUT [--per-task 2] [--tries 6]

For every small-suite task of BENCH (manifest.json), the candidate is the task's starting repo with the commit's source
files applied. The reference candidate must pass the task's hidden tests (ops/delivery/tasks.py score_tree); it becomes
a *correct* item. Mutants change one site on one line the commit added or changed (the mutation operators of
gflo/recipes/test_acceptance.py, applied in place so the rest of the file stays byte-identical) and are kept as
*defective* items only when the hidden tests fail on them. Items hold private task content: OUT stays on the rig.
OUT/<commit>/{ref,mut-N}.json, OUT/<commit>/done.json (counts), OUT/items.json (counts per task: commit-safe).
"""
import argparse
import ast
import difflib
import json
import random
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
from gflo.recipes.test_acceptance import apply, mutation_sites  # noqa: E402
from ops.delivery.tasks import score_tree  # noqa: E402

WRAP = ('compare', 'operator')  # expression replacements get parentheses, so precedence never changes


def changed_lines(before, after):
    """1-based lines of `after` that the change added or replaced."""
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    return {j + 1 for tag, _, _, j1, j2 in matcher.get_opcodes() if tag in ('replace', 'insert') for j in range(j1, j2)}


def local_mutants(source, lines):
    """Mutants changing one single-line site on one of `lines`; every other byte of the file is kept."""
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    text = source.splitlines(keepends=True)
    found = []
    for site in mutation_sites(tree):
        kind, index, _ = site
        node = nodes[index]
        if node.lineno not in lines or node.lineno != node.end_lineno:
            continue
        if kind == 'drop_not':
            new = '(' + ast.get_source_segment(source, node.operand) + ')'
        else:
            mutated_tree = ast.parse(source)
            apply(mutated_tree, site)
            new = ast.unparse(list(ast.walk(mutated_tree))[index])
            if kind in WRAP:
                new = '(' + new + ')'
        line = text[node.lineno - 1].encode()  # AST column offsets count UTF-8 bytes
        changed = line[:node.col_offset].decode() + new + line[node.end_col_offset:].decode()
        mutated = ''.join(text[:node.lineno - 1] + [changed] + text[node.lineno:])
        try:
            if ast.dump(ast.parse(mutated)) == ast.dump(tree):
                continue
        except SyntaxError:
            continue
        found.append({'kind': kind, 'line': node.lineno, 'source': mutated})
    return found


def item(commit, objective, before, after, label, mutation=None):
    """What the QA model sees: objective, unified patch of the source files, full text of the changed files."""
    patch = ''.join(''.join(difflib.unified_diff(before.get(path, '').splitlines(keepends=True),
                                                 after[path].splitlines(keepends=True), 'a/' + path, 'b/' + path))
                    for path in sorted(after))
    value = {'commit': commit, 'label': label, 'objective': objective, 'patch': patch, 'files': dict(after)}
    if mutation:
        value['mutation'] = mutation
    return value


def candidate_tree(repo, files, where):
    shutil.copytree(repo, where, symlinks=True)
    for path, text in files.items():
        target = Path(where) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return where


def build_task(bench, group, commit, out, store, per_task, tries):
    mined, tasks = bench / group['mined'], bench / group['tasks']
    record = json.loads((mined / commit / 'record.json').read_text())
    objective = json.loads((tasks / commit / 'task.json').read_text())['objective']
    before, after = {}, {}
    for path in record['source_files']:
        old, new = mined / commit / 'base' / path, mined / commit / 'commit' / path  # trees start at the task's subdir
        if old.exists():
            before[path] = old.read_text()
        if new.exists():
            after[path] = new.read_text()
    if not after or after == before:
        raise SystemExit(f'{commit}: the commit source files were not found under {mined / commit}; check the record paths')
    with tempfile.TemporaryDirectory() as scratch:
        def hidden_pass(files, name):
            tree = candidate_tree(tasks / commit / 'repo', files, Path(scratch) / name)
            try:
                return score_tree(mined, tasks, store, commit, tree, name, 'qa-item', 0)['hidden_pass']
            finally:
                shutil.rmtree(tree, ignore_errors=True)

        if not hidden_pass(after, 'qa-ref'):
            return {'skipped': 'reference fails its hidden tests'}
        (out / 'ref.json').write_text(json.dumps(item(commit, objective, before, after, 'correct'), indent=1) + '\n')
        candidates = [(path, m) for path in sorted(after) if path.endswith('.py')
                      for m in local_mutants(after[path], changed_lines(before.get(path, ''), after[path]))]
        random.Random(commit).shuffle(candidates)  # deterministic spread over files and sites
        kept = tried = 0
        for path, mutant in candidates[:tries]:
            if kept == per_task:
                break
            tried += 1
            files = dict(after, **{path: mutant['source']})
            if not hidden_pass(files, f'qa-mut-{tried}'):
                kept += 1
                mutation = {'path': path, 'line': mutant['line'], 'kind': mutant['kind']}
                (out / f'mut-{kept}.json').write_text(
                    json.dumps(item(commit, objective, before, files, 'defective', mutation), indent=1) + '\n')
    return {'correct': 1, 'defective': kept, 'tried': tried}


def build(bench, out, store, per_task=2, tries=6):
    bench, out = Path(bench), Path(out)
    manifest = json.loads((bench / 'manifest.json').read_text())
    counts = {}
    for group in manifest['small']:
        for commit in group['commits']:
            done = out / commit / 'done.json'
            if done.exists():
                counts[commit] = json.loads(done.read_text())
                continue
            (out / commit).mkdir(parents=True, exist_ok=True)
            counts[commit] = build_task(bench, group, commit, out / commit, store, per_task, tries)
            done.write_text(json.dumps(counts[commit]) + '\n')
            print(commit, json.dumps(counts[commit]), flush=True)
    (out / 'items.json').write_text(json.dumps(counts, indent=1) + '\n')
    return counts


def load(out):
    """All items of OUT, as (id, item), in a stable order."""
    return [(f'{p.parent.name}/{p.stem}', json.loads(p.read_text()))
            for p in sorted(Path(out).glob('*/*.json')) if p.name != 'done.json']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    building = sub.add_parser('build')
    building.add_argument('bench')
    building.add_argument('out')
    building.add_argument('--per-task', type=int, default=2)
    building.add_argument('--tries', type=int, default=6)
    args = parser.parse_args()
    bench = Path(args.bench).resolve()
    print(json.dumps(build(bench, Path(args.out).resolve(), bench / 'envs', args.per_task, args.tries), indent=1))


if __name__ == '__main__':
    main()
