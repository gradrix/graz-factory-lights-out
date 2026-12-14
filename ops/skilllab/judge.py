#!/usr/bin/env python3
"""AI judge for skills-lab runs (unit 31; a paid judge allowed by the owner, 2026-12-13).

  judge.py grade JOB_DIR... --suite DIR --rows ROWS.jsonl... --out JUDGE.jsonl [--model codex:gpt-6.1-sol] [--max 200]
  judge.py compare JUDGE.jsonl --arm ARM [--base none]

grade: for every trial, a hosted model (gflo.hosted: Codex in its isolated container, read-only workspace) reads only the
task's instruction, its rubric (Must-do / Must-avoid / Best-practice bullets) and the files the agent produced, never the
arm, the skill or the other runs, and marks each bullet. Its score is the mean of the share of must-dos met, the share of
must-avoids not violated and the share of best practices followed. Trials already in OUT are skipped, so a batch can
resume; at most --max model calls per invocation. compare: the paired per-task difference of judge scores between two
arms (lab.paired), the input of promote.py's judge gate (via labplan.py).
"""
import argparse
import json
import random
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402

SECTIONS = (('must_do', 'Must-do'), ('must_avoid', 'Must-avoid'), ('best_practice', 'Best-practice'))
MAX_FILE = 200_000  # bytes of one produced file shown to the judge
RETRY_LATER = 75  # exit code of a round in which every call failed (e.g. the account's usage limit): not a spent round
hosted_launch = None  # gflo.hosted.launch, imported on first use


def rubric_bullets(text):
    """{'must_do': [...], 'must_avoid': [...], 'best_practice': [...]} from a skill2env rubric.md."""
    out, current = {key: [] for key, _ in SECTIONS}, None
    titles = {title.lower(): key for key, title in SECTIONS}
    for line in text.splitlines():
        heading = re.match(r'^#+\s*(.+?)\s*$', line)
        if heading:
            current = titles.get(heading.group(1).lower())
            continue
        bullet = re.match(r'^\s*[-*]\s+(.+)$', line)
        if bullet and current:
            out[current].append(bullet.group(1).strip())
    return out


def prompt_for(bullets):
    numbered = []
    for key, title in SECTIONS:
        numbered.append(f'{title} ({key}):')
        numbered += [f'  {i + 1}. {b}' for i, b in enumerate(bullets[key])]
    return (
        'You grade one finished task. The workspace holds instruction.md (the request), and produced/ (every file the '
        'worker delivered; it may be empty). Read them; do not change anything.\n\n'
        'Mark every rubric point below against what was actually produced:\n'
        '- must_do: 1 if the produced work meets it, else 0;\n'
        '- must_avoid: 1 if the produced work VIOLATES it, else 0;\n'
        '- best_practice: 1 if the produced work follows it, else 0.\n'
        'Judge only the delivered files. Missing files meet nothing.\n\n' + '\n'.join(numbered) +
        '\n\nAnswer with one JSON object only, no prose: {"must_do": [..], "must_avoid": [..], "best_practice": [..]} '
        'with exactly one 0 or 1 per point, in order.')


def parse(text, bullets):
    found = re.search(r'\{.*\}', text or '', re.S)
    if not found:
        return None
    try:
        marks = json.loads(found.group(0))
    except ValueError:
        return None
    for key, _ in SECTIONS:
        values = marks.get(key)
        if not isinstance(values, list) or len(values) != len(bullets[key]) or any(v not in (0, 1) for v in values):
            return None
    return marks


def score(marks):
    parts = []
    if marks['must_do']:
        parts.append(sum(marks['must_do']) / len(marks['must_do']))
    if marks['must_avoid']:
        parts.append(1 - sum(marks['must_avoid']) / len(marks['must_avoid']))
    if marks['best_practice']:
        parts.append(sum(marks['best_practice']) / len(marks['best_practice']))
    return round(sum(parts) / len(parts), 4) if parts else None


def workspace(task_dir, trial_dir):
    w = Path(tempfile.mkdtemp(prefix='judge-'))
    shutil.copy(Path(task_dir) / 'instruction.md', w / 'instruction.md')
    produced = w / 'produced'
    produced.mkdir()
    artifacts = Path(trial_dir) / 'artifacts'
    for path in sorted(artifacts.rglob('*')) if artifacts.exists() else []:
        if path.is_file() and 'logs' not in path.relative_to(artifacts).parts[:1] and path.name != 'manifest.json':
            target = produced / path.relative_to(artifacts)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()[:MAX_FILE]
            target.write_bytes(data)
    return w


def grade(job_dirs, suite, rows, out, model='codex:gpt-6.1-sol', limit=200, launch=None, seed=0):
    global hosted_launch
    if launch is None:
        if hosted_launch is None:
            from gflo.hosted import launch as imported
            hosted_launch = imported
        launch = hosted_launch
    arm_of = {r['trial']: r for r in rows}
    done = {r['trial'] for r in lab._read_rows([out])} if Path(out).exists() else set()
    jobs = [j for d in job_dirs for j in (lab.job_dirs(d) or [Path(d)])]  # a cell's jobs root or a job directory
    trials = [t for d in jobs for t in sorted(Path(d).iterdir()) if t.is_dir() and (t / 'result.json').exists()]
    random.Random(seed).shuffle(trials)  # arms interleaved: a drift of the judge does not hit one arm
    calls = graded = 0
    for trial in trials:
        row = arm_of.get(trial.name)
        if trial.name in done or row is None or calls >= limit:
            continue
        task_dir = Path(suite) / row['task'].split('/')[-1]
        rubric = task_dir / 'tests' / 'rubric.md'
        if not rubric.exists():
            continue
        bullets = rubric_bullets(rubric.read_text())
        w = workspace(task_dir, trial)
        calls += 1
        try:
            meta = launch(prompt_for(bullets), w, w.parent / f'{w.name}-out', model=model, readonly=True, timeout=600)
            marks = parse(meta.get('text'), bullets)
        except Exception as error:  # an infrastructure failure is recorded, never scored
            marks, meta = None, {'error': str(error)[:200]}
        finally:
            shutil.rmtree(w, ignore_errors=True)
            shutil.rmtree(w.parent / f'{w.name}-out', ignore_errors=True)
        entry = {'trial': trial.name, 'task': row['task'], 'arm': row['arm'], 'model': model,
                 'judge': score(marks) if marks else None, 'marks': marks, 'error': None if marks else (meta.get('error') or 'unparsed')}
        graded += entry['judge'] is not None
        with Path(out).open('a') as f:
            f.write(json.dumps(entry) + '\n')
    grade.graded = graded
    return calls


def compare(entries, arm, base='none'):
    result = lab.paired(entries, arm, base, 'judge')
    return dict(result or {'diff': None, 'low90': None, 'high90': None}, arm=arm, base=base,
                model=next((e['model'] for e in entries), None))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='command', required=True)
    g = sub.add_parser('grade')
    g.add_argument('job_dirs', nargs='+')
    g.add_argument('--suite', required=True)
    g.add_argument('--rows', nargs='+', required=True)
    g.add_argument('--out', required=True)
    g.add_argument('--model', default='codex:gpt-6.1-sol')
    g.add_argument('--max', type=int, default=200)
    c = sub.add_parser('compare')
    c.add_argument('judged')
    c.add_argument('--arm', required=True)
    c.add_argument('--base', default='none')
    a = p.parse_args(argv)
    if a.command == 'grade':
        calls = grade(a.job_dirs, a.suite, lab._read_rows(a.rows), a.out, a.model, a.max)
        print(f'{calls} judge calls, {grade.graded} graded')
        if calls and not grade.graded:
            sys.exit(RETRY_LATER)
    else:
        print(json.dumps(compare(lab._read_rows([a.judged]), a.arm, a.base), indent=1))


if __name__ == '__main__':
    main()
