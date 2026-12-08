"""Role benchmark: every (model, skill) cell of a role on the private benchmark, through the model router (rig).

  rolebench.py run OUT --bench BENCH --config BASE --role coder --models A,B --skills none,sflo,matt [--items screen|all]
  rolebench.py report OUT

Design: docs/decisions/architecture/017-role-benchmark-design.md. Models are registry names (ops/models/registry.json)
served by ops/serve.py; skills are arms of ops/skills/arms.json. Cells run grouped by model, so the router switches
once per model. BASE is a factory config holding endpoint, api_key_file and sandbox image; each cell overlays model,
reasoning (the registry's level for that model, else BASE's), review_reasoning and skill_file.

Coder role: the seed's small tasks through ops/delivery/drive.py (arm single); score = hidden tests passing on the
final candidate (hidden_pass), whatever the review decided. The same model works and reviews, so a coder cell measures
the model as a whole factory loop. OUT/coder/MODEL/SKILL/results.jsonl is resumable; OUT is bound to the code revision
(from .git, or GFLO_CODE in a git-archive snapshot; unknown is refused), the base config and each model's registry entry,
and refuses results from another. `report` writes OUT/summary.json and
OUT/report.md with counts only (no task content).
"""
import argparse
import json
from pathlib import Path
import statistics
import sys
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SKILLS = REPO / 'ops' / 'skills'
REGISTRY = REPO / 'ops' / 'models' / 'registry.json'
SUBSETS = HERE / 'rolebench.json'
ROLES = ('coder',)
sys.path.insert(0, str(HERE))
from gate import code_revision, drive as gate_drive, rows  # noqa: E402


def cell_config(base, registry, model, role, arm):
    if model not in registry['models']:
        raise SystemExit(f'unknown model {model!r}; registry has {", ".join(registry["models"])}')
    arms = json.loads((SKILLS / 'arms.json').read_text())['arms']
    if arm not in arms:
        raise SystemExit(f'unknown skill arm {arm!r}; known: {", ".join(arms)}')
    level = registry['models'][model].get('reasoning', base.get('reasoning', 'medium'))
    config = dict(base, model=model, reasoning=level, review_reasoning=level)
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


def claim(out, registry, models, base):
    """Bind OUT to the code revision, the base config and each model's registry entry (plus the router image)."""
    code = code_revision()
    if code == 'unknown':
        raise SystemExit('code revision unknown (no .git here): set GFLO_CODE to the snapshot commit, as ops/rig_rolebench.sh does')
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'identity.json'
    identity = json.loads(path.read_text()) if path.exists() else {'code': code, 'image': registry['image'], 'base': base, 'models': {}}
    if identity['code'] != code or identity['image'] != registry['image'] or identity.get('base') != base:
        raise SystemExit(f'{out} holds results for code {identity["code"]}, image {identity["image"]} and another base config; use a new OUT')
    for model in models:
        entry = registry['models'][model]
        if identity['models'].setdefault(model, entry) != entry:
            raise SystemExit(f'{out} holds results for another registry entry of {model}; use a new OUT')
    path.write_text(json.dumps(identity, indent=1) + '\n')


def preflight(config):
    """One short request with the cell's model and reasoning level; raises with the server's message on refusal."""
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


def run_coder(bench, out, base, registry, manifest, models, arms, items, subsets):
    claim(out, registry, models, base)
    groups = coder_groups(manifest, items, subsets)
    for model in models:
        first = cell_config(base, registry, model, 'coder', arms[0])
        try:
            preflight(first)
        except Exception as error:  # a refused model is recorded and the matrix goes on
            (out / 'coder' / model).mkdir(parents=True, exist_ok=True)
            (out / 'coder' / model / 'preflight.json').write_text(json.dumps({'error': str(error)[:1000]}, indent=1) + '\n')
            print(f'{model}: preflight failed, skipped: {error}', flush=True)
            continue
        (out / 'coder' / model / 'preflight.json').unlink(missing_ok=True)  # a pass on rerun clears an old failure
        for arm in arms:
            cell = out / 'coder' / model / arm
            cell.mkdir(parents=True, exist_ok=True)
            config = cell / 'config.json'
            config.write_text(json.dumps(cell_config(base, registry, model, 'coder', arm), indent=1) + '\n')
            for group, commits in groups:
                drive(bench, group, cell, config, commits)


def summarize(out):
    summary = {}
    for results in sorted(Path(out).glob('*/*/*/results.jsonl')):
        cell = results.parent
        found = rows(results)
        times = [r['elapsed_s'] for r in found if isinstance(r.get('elapsed_s'), (int, float))]
        summary.setdefault(cell.parent.parent.name, {}).setdefault(cell.parent.name, {})[cell.name] = {
            'items': len(found), 'hidden_pass': sum(bool(r.get('hidden_pass')) for r in found if r.get('scored')),
            'delivered': sum(bool(r.get('delivered')) for r in found if r.get('scored')),
            'false_accepts': sum(bool(r.get('false_accept')) for r in found if r.get('scored')),
            'unscored': sum(not r.get('scored') for r in found),
            'median_s': round(statistics.median(times)) if times else None}
    return summary


def report(out):
    out = Path(out)
    summary = summarize(out)
    lines = []
    for role, models in summary.items():
        lines += [f'## {role}', '', '| Model | Skill | Items | Hidden tests pass | Delivered | False accepts | Unscored | Median s |',
                  '|---|---|---|---|---|---|---|---|']
        for model, cells in models.items():
            for arm, s in cells.items():
                lines.append(f'| {model} | {arm} | {s["items"]} | {s["hidden_pass"]} | {s["delivered"]} | '
                             f'{s["false_accepts"]} | {s["unscored"]} | {s["median_s"]} |')
        lines.append('')
    skipped = sorted(p.parent.name for p in out.glob('*/*/preflight.json'))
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
    running.add_argument("--items", default="screen", help="all, or a subset named in ops/benchmark/rolebench.json (screen, pilot)")
    reporting = sub.add_parser('report')
    reporting.add_argument('out')
    args = parser.parse_args()
    if args.command == 'report':
        report(args.out)
        return
    bench = Path(args.bench).resolve()
    run_coder(bench, Path(args.out).resolve(), json.loads(Path(args.config).read_text()), json.loads(REGISTRY.read_text()),
              json.loads((bench / 'manifest.json').read_text()), args.models.split(','), args.skills.split(','),
              args.items, json.loads(SUBSETS.read_text()))


if __name__ == '__main__':
    main()
