"""The factory improves itself (owner, 2026-12-11: "factory has to be autonomous").

  improve.py run --config CONFIG [--ledger ~/factory/ledger.jsonl] [--proposals ~/factory/proposals.jsonl]
                 [--repo gradrix/gflo] [--api URL] [--token-file ~/.local/state/forgejo/factory-token] [--dry-run]

Reads the ledger of finished change builds (ops/factory/request.py `remember`: outcome, failed steps and their
acceptance messages, repair diagnoses, unmet criteria, errors), asks the planner role which problems recur in the
factory platform itself (not in the requested changes), and files at most one new proposal per run as an "Ask the
factory" change request on the factory's own repository. The issue loop then builds it into a pull request like any
other change; merging stays with the owner. Bounded: evidence from at least two runs, MAX_OPEN proposals open at once,
a problem already proposed is never proposed again (OUT proposals file, and open issues are checked).
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import engine  # noqa: E402
import modes  # noqa: E402
import experience  # noqa: E402

MAX_OPEN = 2       # factory self-proposals open at once
MAX_RUNS = 40      # most recent troubled runs shown to the model
LABELS = ('factory', 'change', 'self-improvement')

PROPOSE = """You improve a software factory: a local system that turns an owner's change request into small steps,
builds and tests each step with a coding model, repairs failures, checks the whole change against the request and
opens a pull request. You get the factory's recent troubled runs (what stopped, the acceptance messages, the repair
diagnoses, the unmet criteria, errors), the problems already proposed, and the factory's file list. Find ONE problem
in the factory itself (its prompts, limits, checks, environment setup, scheduling, tooling), not in the code the runs
were building, that recurs in at least two runs and whose fix would let future runs succeed without the owner. Answer
with one JSON object: {"problem": null when no such problem exists, or one sentence naming it, "key": a short stable
kebab-case name for it, "runs": the run paths that show it (at least two), "title": an issue title, "objective": what
must be true after the fix, naming the files to change when known, "acceptance": 1-5 checkable criteria, including a
test that fails without the fix}. Prefer null to a weak or one-off problem.
Failure attribution is a hint, not a proven cause: confirm it from the evidence. Infrastructure interruptions,
environment faults and evaluator errors are not evidence that the coder needs a new prompt. Target the responsible
controller, environment or evaluator instead. Relevant successful experiences include only observed delivery checks;
reuse their effective steps when relevant, without claiming their whole implementation was independently correct.
Proposals never promote themselves: the trusted controller requires its separate outcome/regression gate."""


def factory_files(root, limit=600, parts=('gflo', 'ops', 'tests', 'docs')):
    """The factory's own code, tests and docs (not its evaluation fixtures); it runs from a `git archive` snapshot on the
    rig, which is no git repository."""
    files = sorted(str(p.relative_to(root)) for part in parts for p in (Path(root) / part).rglob('*') if p.is_file()
                   and not any(part.startswith('.') or part == '__pycache__' for part in p.relative_to(root).parts))
    return '\n'.join(files[:limit]) + (f'\n... and {len(files) - limit} more files' if len(files) > limit else '')


def troubled(ledger):
    """Finished runs that stopped, were rejected, failed or needed repairs, newest last."""
    path = Path(ledger).expanduser()
    rows = experience.rows(path)
    return [dict(r, failure_attribution=experience.classify(r)) for r in rows if r.get('event') != 'release' and
            (r.get('outcome') != 'delivered' or r.get('repairs'))][-MAX_RUNS:]


def check(answer, runs, known):
    if not isinstance(answer, dict) or 'problem' not in answer:
        return 'answer needs "problem" (null or one sentence)'
    if answer['problem'] is None:
        return None
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{2,60}', str(answer.get('key', ''))):
        return '"key" must be a short kebab-case name'
    if answer['key'] in known:
        return f'"{answer["key"]}" was proposed already; find another problem or answer null'
    cited = [r for r in answer.get('runs', []) if r in runs]
    if len(set(cited)) < 2:
        return '"runs" must name at least two of the given run paths'
    if not str(answer.get('title') or '').strip() or not str(answer.get('objective') or '').strip():
        return 'title and objective are required'
    criteria = answer.get('acceptance')
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 5 or not all(isinstance(c, str) and c.strip() for c in criteria):
        return 'acceptance must be a list of 1-5 criteria'
    return None


class Forgejo:
    def __init__(self, api, token, opener=None):
        self.api, self.token = api.rstrip('/'), token
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def call(self, method, path, data=None):
        request = urllib.request.Request(f'{self.api}/{path}', method=method,
                                         data=None if data is None else json.dumps(data).encode(),
                                         headers={'Authorization': f'token {self.token}', 'Content-Type': 'application/json'})
        with self.opener(request, timeout=60) as response:
            return json.load(response)


def issue_body(answer, entries):
    by_run = {e['run']: e for e in entries}
    lines = ['### What do you need?', '', 'Something changed or built', '', '### Your request', '', answer['objective'], '',
             'Acceptance:'] + [f'- {c}' for c in answer['acceptance']] + ['', '### Why (evidence from the factory\'s own runs)', '',
             answer['problem'], '']
    for run in answer['runs']:
        e = by_run.get(run, {})
        lines.append(f'- `{run}` ({e.get("repo")}#{e.get("issue")}, {e.get("outcome")})')
    lines += ['', f'<sub>Proposed by the GFLO factory itself (ops/factory/improve.py), key `{answer["key"]}`. '
              'It builds this like any change request; merging the pull request stays with the owner.</sub>']
    return '\n'.join(lines)


def run(args, *, client=None, forge=None):
    entries = troubled(args.ledger)
    proposals = Path(args.proposals).expanduser()
    done = [json.loads(line) for line in proposals.read_text().splitlines() if line.strip()] if proposals.exists() else []
    known = {p['key'] for p in done}
    if len(entries) < 2:
        return {'proposed': None, 'reason': f'{len(entries)} troubled runs: nothing recurs yet'}
    forge = forge or Forgejo(args.api, Path(args.token_file).expanduser().read_text().strip())
    open_issues = forge.call('GET', f'repos/{args.repo}/issues?state=open&type=issues&labels=self-improvement&limit=50')
    if len(open_issues) >= MAX_OPEN:
        return {'proposed': None, 'reason': f'{len(open_issues)} proposals open already'}
    config = json.loads(Path(args.config).read_text())
    registry = json.loads(engine.REGISTRY.read_text())
    local = modes.role_config(config, registry, 'planner')
    if client is None:
        from gflo.worker import ModelWorker
        client = ModelWorker(local, None)
    payload = {'runs': entries, 'already_proposed': sorted(known | {i['title'] for i in open_issues}),
               'successful_experiences': experience.successful(args.ledger, repo=args.repo),
               'files': factory_files(HERE.parents[1])}
    runs = {e['run'] for e in entries}
    answer = engine.ask_json(client, local, PROPOSE, json.dumps(payload), lambda a: check(a, runs, known), 'improve')
    if answer['problem'] is None:
        return {'proposed': None, 'reason': 'the model found no recurring factory problem'}
    if args.dry_run:
        return {'proposed': answer, 'dry_run': True}
    labels = {l['name']: l['id'] for l in forge.call('GET', f'repos/{args.repo}/labels?limit=50')}
    issue = forge.call('POST', f'repos/{args.repo}/issues', {
        'title': answer['title'], 'body': issue_body(answer, entries), 'labels': [labels[n] for n in LABELS if n in labels]})
    proposals.parent.mkdir(parents=True, exist_ok=True)
    with proposals.open('a') as f:
        f.write(json.dumps({'at': round(time.time()), 'key': answer['key'], 'issue': issue.get('html_url'),
                            'problem': answer['problem'], 'runs': answer['runs']}) + '\n')
    return {'proposed': answer['key'], 'issue': issue.get('html_url')}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    r = sub.add_parser('run')
    r.add_argument('--config', required=True)
    r.add_argument('--ledger', default='~/factory/ledger.jsonl')
    r.add_argument('--proposals', default='~/factory/proposals.jsonl')
    r.add_argument('--repo', default='gradrix/gflo')
    r.add_argument('--api', default='https://git.ts.vpn.lmgx.site/api/v1')
    r.add_argument('--token-file', default='~/.local/state/forgejo/factory-token')
    r.add_argument('--dry-run', action='store_true')
    print(json.dumps(run(parser.parse_args(argv))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
