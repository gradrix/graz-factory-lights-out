#!/usr/bin/env python3
"""Promote a measured skill to the public skills repository (unit 31). Automatic by the owner's choice (2026-12-13);
every gate below must pass, else nothing is written.

  promote.py SKILL_DIR --search SEARCH.json --heldout HELDOUT.json [--judge JUDGE.json] --repo CLONE
             [--private-terms FILE] [--source TEXT] [--code SHA] [--push]

Gates:
  1. `lab.py compare` verdict `helps` on the search split and again on the held-out split (same arm, same base);
  2. every held-out run is audited and at least half verify delivery of an exact skill entry;
  3. the judge (rubric grades of the held-out runs, `judge.py`) is not worse: its 90% interval's upper end >= 0;
  4. privacy: no private term (one per line in --private-terms, kept on the rig), no mesh or LAN address, e-mail,
     secret-shaped string or private host name in any file of the skill.
Writes CLONE/skills/NAME/ (the skill's files plus EVIDENCE.md), commits, and with --push pushes to the clone's origin.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

PATTERNS = {
    'mesh or LAN address': re.compile(r'\b(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b'),
    'e-mail': re.compile(r'\b[\w.+-]+@[\w-]+\.[\w.-]+\b'),
    'secret-shaped string': re.compile(r'\b(?:gh[opsu]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|[A-Fa-f0-9]{40,}|[A-Za-z0-9+/]{48,}={0,2})\b'),
    'private host name': re.compile(r'\b[\w-]+\.(?:lan|internal|local)\b|ts\.vpn\.|\.lmgx\.site'),
}


def privacy_findings(skill_dir, terms=()):
    found = []
    for path in sorted(Path(skill_dir).rglob('*')):
        if not path.is_file():
            continue
        text = path.read_text(errors='replace')
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(text):
                found.append(f'{path.name}: {label} {match.group(0)[:12]}...')
        lowered = text.lower()
        for term in terms:
            if term and term.lower() in lowered:
                found.append(f'{path.name}: private term #{terms.index(term) + 1}')
    return found


def gates(search, heldout, judge=None, terms=(), skill_dir=None, min_opened=0.5):
    """(passed, reasons): every reason names a gate that failed."""
    reasons = []
    for label, result in (('search', search), ('held-out', heldout)):
        if result.get('verdict') != 'helps':
            reasons.append(f'{label} verdict is {result.get("verdict")!r}, not helps')
    if search.get('arm') != heldout.get('arm') or search.get('base') != heldout.get('base'):
        reasons.append('search and held-out compare different arms')
    share = heldout.get('skill_read_verified_share')
    count, total = heldout.get('skill_read_verified'), heldout.get('skill_read_total')
    if (type(count) is not int or type(total) is not int or total <= 0 or not 0 <= count <= total
            or heldout.get('skill_read_unknown') != 0 or type(share) not in (int, float)
            or share != count / total or share < min_opened):
        reasons.append(f'needs complete held-out read evidence and verified entry reads in at least {min_opened:.0%} of runs')
    if judge is None:
        reasons.append('no judge result for the held-out runs')
    elif judge.get('high90') is None or judge['high90'] < 0:
        reasons.append(f'judge rates the arm worse (90% interval up to {judge.get("high90")})')
    if skill_dir is not None:
        reasons += [f'privacy: {f}' for f in privacy_findings(skill_dir, list(terms))]
    return not reasons, reasons


def evidence(name, search, heldout, judge, source, code):
    s, h = search['metrics'], heldout['metrics']

    def line(label, m):
        if not m:
            return f'| {label} | - | - | - |'
        return (f'| {label} | {m["base_mean"]} | {m["arm_mean"]} | {m["diff"]:+} ({m["low90"]:+} to {m["high90"]:+}) |')

    rows = '\n'.join(line(label, h.get(key)) for key, label in (
        ('score', 'verifier score'), ('passed', 'fully passed'), ('turns', 'agent turns'), ('tool_calls', 'tool calls'),
        ('tokens_in', 'input tokens'), ('tokens_out', 'output tokens'), ('agent_s', 'agent seconds')))
    j = (f'Judge (rubric grades of the held-out runs): {judge["diff"]:+} ({judge["low90"]:+} to {judge["high90"]:+}), '
         f'model {judge.get("model", "?")}.') if judge else ''
    return f"""# Evidence: {name}

Promoted {date.today().isoformat()} by the skills lab of
[graz-factory-lights-out](https://github.com/gradrix/graz-factory-lights-out) (`ops/skilllab/`), code {code}.

- Arm `{heldout['arm']}` against `{heldout['base']}` (no skill), model {heldout.get('model', 'see cell')}, agent Pi in
  Harbor, tasks from skill2env-lite. Each task ran several times per arm; differences are per task, paired.
- Search split: {s['score']['tasks']} tasks, score {s['score']['diff']:+} (90% {s['score']['low90']:+} to {s['score']['high90']:+}).
- Held-out split (never used to choose or change the skill): {h['score']['tasks']} tasks. Noise floor of the no-skill arm:
  ±{heldout['noise']['halfwidth']}. Exact skill entry delivered before a later assistant turn in {heldout['skill_read_verified']} of {heldout['skill_read_total']} runs.

| Held-out measure | no skill | with skill | difference (90% interval) |
|---|---|---|---|
{rows}

{j}

Source: {source or 'written for this repository'}.
"""


def promote(skill_dir, search, heldout, judge, repo, terms=(), source='', code='', push=False):
    ok, reasons = gates(search, heldout, judge, terms, skill_dir)
    if not ok:
        return False, reasons
    name = Path(skill_dir).name
    target = Path(repo) / 'skills' / name
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(skill_dir, target)
    target.joinpath('EVIDENCE.md').write_text(evidence(name, search, heldout, judge, source, code))
    git = ['git', '-C', str(repo)]
    subprocess.run(git + ['add', '-A', f'skills/{name}'], check=True)
    message = (f'{name}: held-out score {heldout["metrics"]["score"]["diff"]:+} '
               f'({heldout["metrics"]["score"]["low90"]:+} to {heldout["metrics"]["score"]["high90"]:+}) '
               f'against no skill on {heldout["metrics"]["score"]["tasks"]} tasks')
    subprocess.run(git + ['commit', '-q', '-m', message], check=True)
    if push:
        subprocess.run(git + ['push', '-q', 'origin', 'HEAD:main'], check=True)
    return True, [message]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('skill_dir')
    p.add_argument('--search', required=True)
    p.add_argument('--heldout', required=True)
    p.add_argument('--judge')
    p.add_argument('--repo', required=True)
    p.add_argument('--private-terms')
    p.add_argument('--source', default='')
    p.add_argument('--code', default='')
    p.add_argument('--push', action='store_true')
    a = p.parse_args(argv)
    load = lambda f: json.loads(Path(f).read_text())  # noqa: E731
    terms = [t.strip() for t in Path(a.private_terms).read_text().splitlines() if t.strip()] if a.private_terms else []
    ok, notes = promote(a.skill_dir, load(a.search), load(a.heldout), load(a.judge) if a.judge else None, a.repo,
                        terms, a.source, a.code, a.push)
    print(('promoted: ' if ok else 'not promoted:\n  ') + '\n  '.join(notes))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
