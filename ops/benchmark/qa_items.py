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
import hashlib
import subprocess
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


# ---------- harvested items (unit 25 stage 2c): real model patches, labelled by the hidden tests ----------

def patch_paths(patch):
    """Paths the patch leaves in place (b/ side), in order; deleted files (+++ /dev/null) are skipped."""
    return [line[6:].strip() for line in patch.splitlines() if line.startswith('+++ b/')]


def harvest_one(bench, groups, run, out, store):
    """One coder run directory (task.json + change.patch) as a QA item: the patch applied to the task's repository,
    labelled correct or defective by the task's hidden tests. Returns the item's file, or a skip reason."""
    patch = (run / 'change.patch').read_text(errors='replace')
    repo = Path(json.loads((run / 'task.json').read_text())['repo'])
    commit, tasks = repo.parent.name, repo.parent.parent
    group = groups.get(tasks.relative_to(bench).as_posix()) if tasks.is_relative_to(bench) else None
    if not patch.strip() or group is None:
        return None, 'empty patch' if not patch.strip() else 'not a benchmark task'
    target = out / commit / f'h-{hashlib.sha256(patch.encode()).hexdigest()[:10]}.json'
    if target.exists():
        return target, 'seen'
    paths = [p for p in patch_paths(patch) if not p.endswith(('.md', '.txt', '.rst'))] or patch_paths(patch)
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / 'tree'
        shutil.copytree(repo, tree, symlinks=True)
        applied = subprocess.run(['git', 'apply', '--whitespace=nowarn', '-'], cwd=tree, input=patch, text=True,
                                 capture_output=True)
        if applied.returncode:
            return None, 'patch does not apply'
        before = {p: (repo / p).read_text(errors='replace') for p in paths if (repo / p).is_file()}
        after = {p: (tree / p).read_text(errors='replace') for p in paths if (tree / p).is_file()}
        if not after or after == before:
            return None, 'no text change'
        hidden = score_tree(bench / group['mined'], tasks, store, commit, tree, 'qa-harvest', 'qa-item', 0)['hidden_pass']
    objective = json.loads((tasks / commit / 'task.json').read_text())['objective']
    value = item(commit, objective, before, after, 'correct' if hidden else 'defective')
    value['source'] = {'run': str(run), 'harvested': True}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value, indent=1) + '\n')
    return target, value['label']


def harvest(bench, roots, out, store, per_label=3):
    """Every coder run under ROOTS whose task is in BENCH, once per distinct patch, then at most PER_LABEL items per task
    and label (deterministic: by patch hash), so one task with many attempts does not dominate. Resumable: an item file
    is the record that its patch was graded; skipped runs are counted, not retried until the next harvest."""
    bench, out = Path(bench), Path(out)
    manifest = json.loads((bench / 'manifest.json').read_text())
    groups = {g['tasks']: g for g in manifest['small']}
    counts = {}
    for root in roots:
        for patch in sorted(Path(root).rglob('change.patch')):
            if 'workspace' in patch.parts or not (patch.parent / 'task.json').exists():
                continue
            _, outcome = harvest_one(bench, groups, patch.parent, out / 'all', store)
            counts[outcome] = counts.get(outcome, 0) + 1
    kept = {}
    shutil.rmtree(out / 'items', ignore_errors=True)  # rebuilt from OUT/all each time, so the caps hold
    (out / 'items').mkdir(parents=True)
    for path in sorted((out / 'all').glob('*/*.json'), key=lambda p: (p.parent.name, p.stem)):
        label = json.loads(path.read_text())['label']
        key = (path.parent.name, label)
        if kept.get(key, 0) < per_label:
            kept[key] = kept.get(key, 0) + 1
            (out / 'items' / path.parent.name).mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, out / 'items' / path.parent.name / path.name)
    labels = {}
    for (_, label), n in kept.items():
        labels[label] = labels.get(label, 0) + n
    summary = {'runs': counts, 'items': labels, 'tasks': len({c for c, _ in kept})}
    (out / 'items' / 'harvest.json').write_text(json.dumps(summary, indent=1) + '\n')
    return summary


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
    harvesting = sub.add_parser('harvest', help='real model patches from coder runs, labelled by hidden tests')
    harvesting.add_argument('bench')
    harvesting.add_argument('out', help='OUT/all keeps every graded patch, OUT/items the balanced item set')
    harvesting.add_argument('roots', nargs='+', help='directories holding coder runs (task.json + change.patch)')
    harvesting.add_argument('--per-label', type=int, default=3)
    args = parser.parse_args()
    bench = Path(args.bench).resolve()
    if args.command == 'harvest':
        print(json.dumps(harvest(bench, args.roots, Path(args.out).resolve(), bench / 'envs', args.per_label), indent=1))
        return
    print(json.dumps(build(bench, Path(args.out).resolve(), bench / 'envs', args.per_task, args.tries), indent=1))


if __name__ == '__main__':
    main()
