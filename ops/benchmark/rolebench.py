"""Role benchmark: every (model, skill) cell of a role on the private benchmark, through the model router (rig).

  rolebench.py run OUT --bench BENCH --config BASE --role coder --models A,B --skills none,sflo,matt [--items screen|all]
  rolebench.py run OUT --bench BENCH --config BASE --role qa --models A,B --skills none,sflo,matt [--qa-items DIR]
  rolebench.py run OUT --bench BENCH --config BASE --role researcher --models A --skills none,sflo,matt [--research-items DIR]
  rolebench.py run OUT --bench BENCH --config BASE --role orchestrator --models A --skills none,sflo,matt [--plan-items DIR]
  rolebench.py report OUT

Design: docs/decisions/architecture/017-role-benchmark-design.md. Models are registry names (ops/models/registry.json)
served on the rig (vLLM since 2026-12-15, ops/models/vllm_serve.sh; the llama.cpp router that switched between models
is gone); skills are arms of ops/skills/arms.json. Cells run grouped by model, so the router switches
once per model. BASE is a factory config holding endpoint, api_key_file and sandbox image; each cell overlays model,
reasoning (the registry's level for that model, else BASE's), review_reasoning and skill_file.

Coder role: the seed's small tasks through ops/delivery/drive.py (arm single); score = hidden tests passing on the
final candidate (hidden_pass), whatever the review decided. The same model works and reviews, so a coder cell measures
the model as a whole factory loop. OUT/coder/MODEL/SKILL/results.jsonl is resumable; OUT is bound to the code revision
(from .git, or GFLO_CODE in a git-archive snapshot; unknown is refused), the base config and each model's registry entry,
and refuses results from another.

QA role: items built by qa_items.py (reference patches labelled correct, one-site mutants that fail the hidden tests
labelled defective); one review request per item with the factory reviewer's prompt and verdict check (gflo/review.py)
plus the role skill. Score: correct items accepted and defective items caught (decision repair), reported apart, with
their mean as `balanced`; malformed verdicts count as neither; `located` counts caught defects whose blocking finding
points within 3 lines of the mutated line. OUT is also bound to the item set.

Researcher role: items built by research.py (code questions from pinned snapshots, web questions checked against their
source at scoring time); tools over the snapshots and the research zone; correct answers, callers F1 and well-formed
tool calls per cell (research.summary). OUT is bound to the item set.

Orchestrator role: items built by plan.py (SWE-bench Verified issues with gold files and functions from the reference
patch); read-only tools over the snapshot; file recall and precision, function recall and steps per cell, a
localization proxy for plan quality (plan.summary). OUT is bound to the item set.

`report` writes OUT/summary.json and OUT/report.md with counts only (no task content).
"""
import argparse
import json
import os
import subprocess
from pathlib import Path
import hashlib
import statistics
import sys
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SKILLS = REPO / 'ops' / 'skills'
REGISTRY = REPO / 'ops' / 'models' / 'registry.json'
SUBSETS = HERE / 'rolebench.json'
ROLES = ('coder', 'qa', 'researcher', 'orchestrator')
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO))
from gate import checkpoint, code_revision, drive as gate_drive, rows  # noqa: E402
import qa_items  # noqa: E402
import research  # noqa: E402
import plan  # noqa: E402
from gflo.review import SYSTEM as REVIEW_SYSTEM, MalformedVerdict, complete, review_schema, validate  # noqa: E402
from gflo.worker import ModelWorker, skill_prompt  # noqa: E402
from gflo import gpu_turn  # noqa: E402


def cell_config(base, registry, model, role, arm):
    if model not in registry['models']:
        raise SystemExit(f'unknown model {model!r}; registry has {", ".join(registry["models"])}')
    arms = json.loads((SKILLS / 'arms.json').read_text())['arms']
    if arm not in arms:
        raise SystemExit(f'unknown skill arm {arm!r}; known: {", ".join(arms)}')
    level = registry['models'][model].get('reasoning', base.get('reasoning', 'medium'))
    # A separate reviewer (base `review_model`) works at its own registry level, never at the coder's: job 145 ran
    # flash-next-coder at the coder's level in the screen and at its own in the features gate (2026-12-11).
    reviewer = base.get('review_model')
    if reviewer and reviewer not in registry['models']:
        raise SystemExit(f'unknown reviewer {reviewer!r}; registry has {", ".join(registry["models"])}')
    review_level = registry['models'][reviewer].get('reasoning', base.get('review_reasoning', 'medium')) if reviewer else level
    config = dict(base, model=model, reasoning=level, review_reasoning=review_level)
    # Sampling arm (unit 25): base `"sampling": "recommended"` sends the registry's publisher settings with every request;
    # otherwise each request keeps its own (greedy for QA and coder, server default for researcher and orchestrator).
    config.pop('sampling', None)
    if base.get('sampling') == 'recommended':
        config['sampling'] = dict(registry['models'][model].get('sampling') or {}, **({'seed': base['seed']} if 'seed' in base else {}))
    config.pop('skill_file', None)
    if arms[arm].get(role):
        config['skill_file'] = str(SKILLS / arms[arm][role])
    return config


def coder_groups(manifest, items, subsets):
    """(group, commits) for the small suite, in manifest order; `screen` keeps only the committed subset."""
    chosen = None if items == 'all' else set(subsets[items]['coder'])
    groups = []
    for group in manifest['small']:
        commits = [c for c in group['commits'] if chosen is None or c in chosen]
        if commits:
            groups.append((group, commits))
    return groups


def claim(out, registry, models, base, inputs=None):
    """Bind OUT to the code revision, the base config, each model's registry entry, the router image and role inputs."""
    code = code_revision()
    if code == 'unknown':
        raise SystemExit('code revision unknown (no .git here): set GFLO_CODE to the snapshot commit of a git archive')
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'identity.json'
    identity = json.loads(path.read_text()) if path.exists() else {'code': code, 'image': registry['image'], 'base': base, 'models': {}}
    if identity['code'] != code or identity['image'] != registry['image'] or identity.get('base') != base:
        raise SystemExit(f'{out} holds results for code {identity["code"]}, image {identity["image"]} and another base config; use a new OUT')
    for model in models:
        entry = registry['models'][model]
        if identity['models'].setdefault(model, entry) != entry:
            raise SystemExit(f'{out} holds results for another registry entry of {model}; use a new OUT')
    for name, value in (inputs or {}).items():
        if identity.setdefault('inputs', {}).setdefault(name, value) != value:
            raise SystemExit(f'{out} holds results for other {name}; use a new OUT')
    path.write_text(json.dumps(identity, indent=1) + '\n')


def preflight(config):
    """One short request with the cell's model and reasoning level; raises with the server's message on refusal."""
    gpu_turn.safe_point()  # it bypasses ModelWorker, so it takes its own safe point (unit 28c)
    body = json.dumps({'model': config['model'], 'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
                       'max_tokens': 16, 'reasoning_effort': config['reasoning']}).encode()
    key = Path(config['api_key_file']).expanduser().read_text().strip()
    request = urllib.request.Request(config['endpoint'].rstrip('/') + '/v1/chat/completions', data=body,
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=600) as response:
            json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f'HTTP {error.code}: {error.read().decode(errors="replace")[:500]}') from error


def drive(bench, group, cell, config, commits):
    gate_drive(bench, group, cell, config, commits, 'single')


def ready(out, role, model, config):
    """Preflight one model; a refusal is recorded in OUT/ROLE/MODEL/preflight.json and the matrix goes on."""
    record = out / role / model / 'preflight.json'
    try:
        preflight(config)
    except Exception as error:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({'error': str(error)[:1000]}, indent=1) + '\n')
        print(f'{model}: preflight failed, skipped: {error}', flush=True)
        return False
    record.unlink(missing_ok=True)  # a pass on rerun clears an old failure
    return True


def cell_dir(out, role, model, arm, config):
    cell = out / role / model / arm
    cell.mkdir(parents=True, exist_ok=True)
    (cell / 'config.json').write_text(json.dumps(config, indent=1) + '\n')
    return cell


def run_coder(bench, out, base, registry, manifest, models, arms, items, subsets):
    groups = coder_groups(manifest, items, subsets)
    claim(out, registry, models, base, {'coder_count': sum(len(commits) for _, commits in groups)})
    for model in models:
        if not ready(out, 'coder', model, cell_config(base, registry, model, 'coder', arms[0])):
            continue
        for arm in arms:
            cell = cell_dir(out, 'coder', model, arm, cell_config(base, registry, model, 'coder', arm))
            for group, commits in groups:
                for commit in commits:  # one at a time, so the GPU can change hands between items (drive.py skips done ones)
                    checkpoint()
                    drive(bench, group, cell, cell / 'config.json', [commit])


QA_SCOPE = ('\nScope of this review: only the source files shown. The change\'s tests exist and are reviewed separately, so '
            'do not report missing or inadequate tests; judge whether the source behaves as the objective requires.')


def qa_payload(config, item):
    """Reuse only files already visible to this reviewer. Keep the system policy first."""
    if config.get('qa_source_first'):
        return json.dumps(dict(files=dict(sorted(item['files'].items())),
                               objective=item['objective'], patch=item['patch']))
    return json.dumps({k: item[k] for k in ('objective', 'patch', 'files')})


def qa_row(client, config, item_id, item, skill=None):
    """One review request for one item; the verdict is checked like the factory's reviewer checks it. SKILL replaces the
    config's skill text (micro-skill search, ops/benchmark/skillsearch.py). The row keeps the verdict for failure analysis
    (rows stay on the rig: items come from private repositories)."""
    started = gpu_turn.Timer()  # pauses for other GPU work are not the item's time (unit 28c)
    row = {'id': item_id, 'label': item['label'], 'scored': True, 'malformed': False, 'decision': None, 'located': False}
    payload = qa_payload(config, item)
    try:
        text = skill_prompt(config) if skill is None else skill
        verdict = validate(complete(client, REVIEW_SYSTEM + QA_SCOPE + text, payload, 'qa', timeout=900,
                                    schema=review_schema(item['files'])), item['files'])
        row['decision'] = verdict['decision']
        row['verdict'] = verdict
        mutation = item.get('mutation')
        row['located'] = bool(mutation) and any(
            f['severity'] in ('critical', 'major') and f['path'] == mutation['path'] and abs(f['line'] - mutation['line']) <= 3
            for f in verdict['findings'])
    except (MalformedVerdict, ValueError) as error:  # the controller's own message, never task content
        row.update(malformed=True, reason=str(error)[:120])
    except Exception as error:  # transport errors and timeouts: unscored, asked again on a rerun
        row.update(scored=False, error=str(error)[:300])
    row.update(started.stamp())
    return row


class _BatchClient(ModelWorker):
    def _before_model_call(self):
        # The coordinator checkpoints only when all sibling calls have drained.
        pass


def qa_groups(config, pending, width):
    """Greedy stable packing. A single over-budget item still gets the normal serial path."""
    budget = config.get('qa_token_budget')
    if budget is None:
        for i in range(0, len(pending), width):
            yield pending[i:i + width]
        return
    if type(budget) is not int or budget < 1:
        raise ValueError('qa_token_budget must be a positive integer')
    client = ModelWorker(config, None)
    model = config.get('review_model') or config['model']
    system = REVIEW_SYSTEM + QA_SCOPE + skill_prompt(config)
    if config.get('review_skill_file'):
        system += skill_prompt(dict(skill_file=config['review_skill_file']))
    group, total = [], 0
    for pair in pending:
        messages = [dict(role='system', content=system), dict(role='user', content=qa_payload(config, pair[1]))]
        data = client._request('/tokenize', dict(model=model, messages=messages,
            reasoning_effort=config['review_reasoning'], chat_template_kwargs=dict(enable_thinking=True)),
            45, max_response_bytes=8 * 1024 * 1024)
        count = data.get('count')
        if type(count) is not int or count < 1:
            raise ValueError('Invalid QA token count')
        cost = count + 4096 + 256  # review.complete reply and template margin
        if group and total + cost > budget:
            yield group
            group, total = [], 0
        group.append(pair)
        total += cost
        if len(group) == width or total >= budget:
            yield group
            group, total = [], 0
    if group:
        yield group


def qa_batches(config, pending, width):
    from concurrent.futures import ThreadPoolExecutor

    if width == 1:
        client = ModelWorker(config, None)
        for key, item in pending:
            checkpoint()
            yield qa_row(client, config, key, item)
        return
    if width not in (2, 4, 8) or config['model'].startswith('codex:') or (config.get('review_model') or '').startswith('codex:'):
        raise ValueError('Parallel QA requires a local model and width 2, 4 or 8')

    def review(pair):
        return qa_row(_BatchClient(config, None), config, *pair)

    with ThreadPoolExecutor(width) as pool:
        for group in qa_groups(config, pending, width):
            gpu_turn.safe_point(strict=True)
            rows = list(pool.map(review, group))
            for row in rows:
                yield dict(row, qa_width=width, batch_size=len(group))


def run_qa(items_dir, out, base, registry, models, arms, width=1):
    items = qa_items.load(items_dir)
    digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    claim(out, registry, models, base, {'qa_items': digest, 'qa_count': len(items), 'qa_width': width})
    for model in models:
        if not ready(out, 'qa', model, cell_config(base, registry, model, 'qa', arms[0])):
            continue
        for arm in arms:
            config = cell_config(base, registry, model, 'qa', arm)
            cell = cell_dir(out, 'qa', model, arm, config)
            results = cell / 'results.jsonl'
            done = {r['id'] for r in qa_rows(results) if r['scored']}
            pending = [(key, item) for key, item in items if key not in done]
            for row in qa_batches(config, pending, width):
                with results.open('a') as stream:
                    stream.write(json.dumps(row) + '\n')


def run_research(items_dir, out, base, registry, models, arms, width=1):
    snapshots, items = research.load(items_dir)
    digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    claim(out, registry, models, base, {'research_items': digest, 'research_count': len(items)})
    tools = research.Tools(snapshots)
    for model in models:
        if not ready(out, 'researcher', model, cell_config(base, registry, model, 'researcher', arms[0])):
            continue
        for arm in arms:
            config = cell_config(base, registry, model, 'researcher', arm)
            cell = cell_dir(out, 'researcher', model, arm, config)
            results = cell / 'results.jsonl'
            done = {r['id'] for r in qa_rows(results) if r['scored']}
            client, skill = ModelWorker(config, None), skill_prompt(config)
            for item in items:
                if item['id'] not in done:
                    checkpoint()
                    with results.open('a') as stream:
                        stream.write(json.dumps(research.research_row(client, config, item, tools, skill)) + '\n')


def run_orchestrator(items_dir, out, base, registry, models, arms):
    snapshots, items = plan.load(items_dir)
    digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    claim(out, registry, models, base, {'plan_items': digest, 'plan_count': len(items)})
    for model in models:
        if not ready(out, 'orchestrator', model, cell_config(base, registry, model, 'orchestrator', arms[0])):
            continue
        for arm in arms:
            config = cell_config(base, registry, model, 'orchestrator', arm)
            cell = cell_dir(out, 'orchestrator', model, arm, config)
            results = cell / 'results.jsonl'
            done = {r['id'] for r in qa_rows(results) if r['scored']}
            client, skill = ModelWorker(config, None), skill_prompt(config)
            for item in items:
                if item['id'] not in done:
                    checkpoint()
                    with results.open('a') as stream:
                        stream.write(json.dumps(plan.plan_row(client, config, item, snapshots[item['id']], skill)) + '\n')


def qa_rows(path):
    latest = {}
    for row in map(json.loads, path.read_text().splitlines() if path.exists() else []):
        latest[row['id']] = row  # a re-asked item's last row counts
    return list(latest.values())


def rate(part, whole):
    return part / whole if whole else 0.0


def qa_summary(found):
    scored = [r for r in found if r['scored'] and not r['malformed']]
    correct = [r for r in found if r['label'] == 'correct' and r['scored']]  # unscored rows are asked again, not counted
    defective = [r for r in found if r['label'] == 'defective' and r['scored']]
    accepted = sum(r['decision'] == 'pass' for r in correct)
    caught = sum(r['decision'] == 'repair' for r in defective)
    times = [r['elapsed_s'] for r in found if r['scored']]
    return {'correct': len(correct), 'accepted_correct': accepted, 'defective': len(defective), 'caught': caught,
            'located': sum(r['located'] for r in defective), 'needs_input': sum(r['decision'] == 'needs_input' for r in scored),
            'malformed': sum(r['malformed'] for r in found), 'unscored': sum(not r['scored'] for r in found),
            'balanced': round((rate(accepted, len(correct)) + rate(caught, len(defective))) / 2, 3),
            'median_s': round(statistics.median(times)) if times else None}


def summarize(out):
    summary = {}
    for results in sorted(Path(out).glob('*/*/*/results.jsonl')):
        cell = results.parent
        role = cell.parent.parent.name
        if role == 'qa':
            value = qa_summary(qa_rows(results))
        elif role == 'researcher':
            value = research.summary(qa_rows(results))
        elif role == 'orchestrator':
            value = plan.summary(qa_rows(results))
        else:
            found = rows(results)
            times = [r['elapsed_s'] for r in found if isinstance(r.get('elapsed_s'), (int, float))]
            value = {'items': len(found), 'hidden_pass': sum(bool(r.get('hidden_pass')) for r in found if r.get('scored')),
                     'delivered': sum(bool(r.get('delivered')) for r in found if r.get('scored')),
                     'false_accepts': sum(bool(r.get('false_accept')) for r in found if r.get('scored')),
                     'unscored': sum(not r.get('scored') for r in found),
                     'median_s': round(statistics.median(times)) if times else None}
        summary.setdefault(role, {}).setdefault(cell.parent.name, {})[cell.name] = value
    return summary


TABLES = {
    'coder': (['Hidden tests pass', 'Delivered', 'False accepts', 'Unscored', 'Median s'],
              lambda s: [s['items'], s['hidden_pass'], s['delivered'], s['false_accepts'], s['unscored'], s['median_s']], 'Items'),
    'qa': (['Correct accepted', 'Defects caught', 'Located', 'Needs input', 'Malformed', 'Unscored', 'Balanced', 'Median s'],
           lambda s: [f'{s["correct"]}/{s["defective"]}', f'{s["accepted_correct"]}/{s["correct"]}', f'{s["caught"]}/{s["defective"]}',
                      s['located'], s['needs_input'], s['malformed'], s['unscored'], s['balanced'], s['median_s']],
           'Items (correct/defective)'),
    'orchestrator': (['File recall', 'File precision', 'Function recall', 'Function precision', 'Items with functions', 'All files found', 'Median steps', 'Well-formed calls', 'Answered after budget', 'No plan', 'Malformed', 'Unscored', 'Median s'],
                     lambda s: [s['items'], s['file_recall'], s['file_precision'], s['function_recall'], s.get('function_precision'), s.get('function_items'), s['all_files'], s['median_steps'],
                                s['well_formed'], s.get('forced', 0), s.get('no_plan', 0), s['malformed'], s['unscored'], s['median_s']], 'Items (localization proxy)'),
    'researcher': (['Correct', 'Answered', 'Callers F1', 'Well-formed calls', 'Idle turns', 'Unscored', 'By kind', 'Median s'],
                   lambda s: [s['items'], s['correct'], s['answered'], s['callers_f1'], s['well_formed'], s.get('idle_turns', 0), s['unscored'],
                              ' '.join(f'{k} {v}' for k, v in s['by_kind'].items()), s['median_s']], 'Items'),
}


def report(out):
    out = Path(out)
    summary = summarize(out)
    lines = []
    for role, models in summary.items():
        columns, values, items = TABLES[role]
        lines += [f'## {role}', '', '| Model | Skill | ' + ' | '.join([items] + columns) + ' |',
                  '|' + '---|' * (len(columns) + 3)]
        for model, cells in models.items():
            for arm, s in cells.items():
                lines.append(f'| {model} | {arm} | ' + ' | '.join(str(v) for v in values(s)) + ' |')
        lines.append('')
    skipped = sorted(f'{p.parent.name} ({p.parent.parent.name})' for p in out.glob('*/*/preflight.json'))
    if skipped:
        lines.append('Skipped at preflight: ' + ', '.join(skipped))
    (out / 'summary.json').write_text(json.dumps(summary, indent=1) + '\n')
    (out / 'report.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    running = sub.add_parser('run')
    running.add_argument('out')
    running.add_argument('--bench', required=True)
    running.add_argument('--config', required=True)
    running.add_argument('--role', choices=ROLES, default='coder')
    running.add_argument('--models', required=True)
    running.add_argument('--skills', default='none')
    running.add_argument('--items', default='screen', help='coder: all, or a subset named in ops/benchmark/rolebench.json (screen, pilot)')
    running.add_argument('--qa-width', type=int, choices=(1, 2, 4, 8), default=1, help='local QA requests per batch')
    running.add_argument('--qa-items', help='qa: directory built by qa_items.py build (default: BENCH/../rolebench/qa-items)')
    running.add_argument('--research-items', help='researcher: directory built by research.py build (default: BENCH/../rolebench/research-items)')
    running.add_argument('--plan-items', help='orchestrator: directory built by plan.py build (default: BENCH/../rolebench/plan-items)')
    reporting = sub.add_parser('report')
    reporting.add_argument('out')
    args = parser.parse_args()
    if args.command == 'report':
        report(args.out)
        return
    bench, out = Path(args.bench).resolve(), Path(args.out).resolve()
    base, registry = json.loads(Path(args.config).read_text()), json.loads(REGISTRY.read_text())
    models, arms = args.models.split(','), args.skills.split(',')
    if args.role == 'orchestrator':
        run_orchestrator(Path(args.plan_items or bench.parent / 'rolebench' / 'plan-items'), out, base, registry, models, arms)
    elif args.role == 'researcher':
        run_research(Path(args.research_items or bench.parent / 'rolebench' / 'research-items'), out, base, registry, models, arms)
    elif args.role == 'qa':
        run_qa(Path(args.qa_items or bench.parent / 'rolebench' / 'qa-items'), out, base, registry, models, arms, args.qa_width)
    else:
        run_coder(bench, out, base, registry, json.loads((bench / 'manifest.json').read_text()), models, arms,
                  args.items, json.loads(SUBSETS.read_text()))


if __name__ == '__main__':
    main()
