#!/usr/bin/env python3
"""Self-healing: the factory fixes its own pipeline (unit 30 slice C, product decision 008). Runs on the rig.

  heal.py classify --run RUN_DIR → {cause, signature, evidence}
  heal.py run --workspace GIT_CHECKOUT --signature S --evidence FILE --issue REPO#N --out DIR → DIR/heal.json, DIR/fix.patch

classify: a build that failed because of the factory itself (an exception in the controller, a budget, a queue that
never started, an exploration that crashed) is the factory's; a step whose tests failed, a final check that rejected the
change or a question for the owner are the request's. Anything unclear is "unknown" and takes the normal retries.

run: Codex (ops/factory/codex_box.sh, writable workspace, login staged by the controller) gets a checkout of GFLO main
(sent by the controller) and the evidence with secrets scrubbed, and is asked for a failing test first, then the fix.
The fix is "verified" only when every gate passes:
  1. it changes a test module under tests/ and code outside tests/, and no protected path;
  2. the changed test modules fail on main and pass with the fix;
  3. the whole suite passes (with jq, so the issue loop's tests run too);
  4. a fresh read-only Codex review approves it and finds no check, guard, budget or boundary weakened.
The rig cannot push: the controller on acer checks the patch's paths again, commits it to Forgejo main (live through
~/gflo-live on the next round), keeps the ledger, reverts a fix after which the same failure came back, and pauses
self-healing after two such fixes in a row (ops/controller/issues.sh, heal_*).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOX = ROOT / 'ops' / 'factory' / 'codex_box.sh'
PROTECTED = re.compile(r'^(ops/lab/|\.githooks/|docs/decisions/|ops/controller/pathguard\.sh$|ops/controller/hosted_auth\.sh$'
                       r'|ops/factory/heal\.py$|tests/test_heal\.py$|ops/factory/codex_box\.sh$)')
SECRET = re.compile(r'\b[0-9a-f]{32,}\b|\bsk-[A-Za-z0-9_-]{16,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9._-]+|\$ANSIBLE_VAULT;[^\n]*'
                    r'|(?i:(token|password|secret|api[_-]?key)["\']?\s*[:=]\s*)["\']?[^\s"\',]+')
FACTORY_ERRORS = re.compile(r'\b(BudgetExceeded|CalledProcessError|EngineError|LeaseLost|TimeoutExpired|KeyError|TypeError|'
                            r'AttributeError|NameError|ValueError|FileNotFoundError|PermissionError|JSONDecodeError|OSError)\b')

FIX = '''You maintain GFLO, a local software factory (this repository). A factory build failed because of the factory itself,
not because of what was asked. Fix the factory so this failure cannot happen again.

Failure signature: {signature}
Issue it happened on: {issue}
Evidence (logs and status, secrets removed):

{evidence}

Rules:
- First write a test under tests/ (unittest, a test_*.py module) that reproduces the failure and fails on the current
  code. Then fix the code so it passes. Keep the change small and in the style of the surrounding code.
- Run the tests you touched with `python -m unittest tests.MODULE` (the issue loop's tests need jq; they skip without it).
- Never weaken a check, guard, budget, review, limit, or boundary to make the failure go away; never touch ops/lab/,
  .githooks/, docs/decisions/, pathguard.sh, hosted_auth.sh, heal.py or codex_box.sh. If the only fix would do that,
  change nothing and explain why in your last message.
- This repository is public. The evidence may come from private repositories: never copy names, paths, values,
  messages or data from it into code, tests, comments or docs; write synthetic test data that has the same shape.
- Update docs/operations.md when behaviour changes. Do not commit; leave the changes in the working tree.
- End with one paragraph: the cause and the fix.'''

REVIEW = '''You review a change that GFLO's self-healing wrote to fix the factory's own pipeline. The change is below as a diff,
with the failure it targets. Approve only if it fixes that failure's cause, it is small and coherent, and it does not
weaken any check, guard, budget, review, limit or safety boundary (look for removed assertions, raised limits, skipped
steps, broadened permissions, disabled tests). The repository is public: also say whether the change copies anything
from the evidence (names, paths, values, messages, data) into the repository. Say whether the evidence shows the failure
mechanism the change addresses (the run's lines show it happening): a fix for a mechanism the evidence does not show, however
plausible, is not evidenced. Answer JSON only:
{{"approve": true|false, "weakens_safeguard": true|false, "copies_evidence": true|false, "evidenced": true|false,
"reason": "one or two sentences"}}

Failure signature: {signature}
Evidence:
{evidence}

Diff:
{diff}'''


def scrub(text):
    return SECRET.sub('[removed]', text)


def signature_of(text):
    line = next((l.strip() for l in text.splitlines() if l.strip()), '')
    line = re.sub(r'/[\w./-]+/', '', line)                 # paths
    line = re.sub(r'\b[0-9a-f]{7,}\b|\d+', 'N', line)      # ids, numbers
    return line[:160]


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


WORKING_S = 600  # a model turn this close to the end: the run was working when its time ran out


def still_working(run):
    """Whether a worker wrote a turn (state/*/attempts/*/trajectory.jsonl) within WORKING_S of the run's end."""
    try:
        end = (run / 'status.json').stat().st_mtime
    except OSError:
        return False
    turns = [p.stat().st_mtime for p in run.glob('state/*/attempts/*/trajectory.jsonl')]
    return bool(turns) and end - max(turns) <= WORKING_S


def classify(run):
    run = Path(run)
    status = read(run / 'status.json', {}) or {}
    record = read(run / 'engine' / 'record.json', {}) or {}
    deploy = read(run / 'deploy' / 'status.json', {}) or {}
    explore = read(run / 'explore' / 'explore.json', {}) or {}
    log = ''
    try:
        full = (run / 'request.log').read_text()
        # the run's timeline (timestamped lines: GPU lease waits, phases) and its end: 2026-12-12 a fixer given only the
        # end could not see that the wall deadline was spent waiting for the GPU
        timeline = [l for l in full.splitlines() if re.match(r'\d\d:\d\d:\d\d ', l)][-60:]
        log = 'Run timeline:\n' + '\n'.join(timeline) + '\n\nEnd of the run log:\n' + full[-3000:]
    except OSError:
        pass
    for ledger in sorted(run.parent.glob('request-budget*.json'))[-1:]:
        log += '\n\nRequest budget ledger (' + ledger.name + '):\n' + ledger.read_text()[-2000:]
    error = status.get('error') or ''
    outcome = status.get('outcome')
    if status.get('phase') == 'failed' and 'BudgetExceeded' in error and still_working(run):
        # the deadline found the worker mid-step, writing turns: the build was slow, not broken (gflo#1, 2026-12-13: a
        # self-heal on such a run wrote a speculative timeout change). The loop tries again; nothing to fix here.
        return {'cause': 'request', 'signature': 'out of time while working', 'evidence': ''}
    if status.get('phase') == 'failed' and FACTORY_ERRORS.search(error):
        return {'cause': 'factory', 'signature': signature_of(error), 'evidence': scrub(error + '\n\n' + log)}
    stopped_at = (record.get('outcome') or {}).get('stopped_at')
    if outcome == 'stopped' and stopped_at == 'queue did not start':
        return {'cause': 'factory', 'signature': 'queue did not start', 'evidence': scrub(log)}
    if outcome == 'stopped' and stopped_at:
        # a step the change queue marks "interrupted" ended on a controller exception, not on its tests or review
        # (2026-12-12: control-plane#1 stopped at mesh-gate on "Review finding needs a valid source location")
        queues = sorted((run / 'engine').glob('queue*/queue.json'), key=lambda q: q.stat().st_mtime)
        step = ((read(queues[-1], {}) or {}).get('done') or {}).get(stopped_at, {}) if queues else {}
        if step.get('status') == 'interrupted' and step.get('detail'):
            tail = ''
            try:
                tail = (queues[-1].parent / 'steps' / stopped_at / 'run.log').read_text()[-3000:]
            except OSError:
                pass
            return {'cause': 'factory', 'signature': 'interrupted: ' + signature_of(step['detail']),
                    'evidence': scrub(f'Step {stopped_at} was interrupted: {step["detail"]}\n\nStep log end:\n{tail}\n\n{log}')}
    if explore.get('verdict') == 'error' and explore.get('error'):
        return {'cause': 'factory', 'signature': 'exploration: ' + signature_of(explore['error']),
                'evidence': scrub(explore['error'])}
    if deploy.get('phase') == 'failed' and FACTORY_ERRORS.search(deploy.get('error') or '') and 'deploy.json' not in deploy.get('error', ''):
        return {'cause': 'factory', 'signature': 'deploy: ' + signature_of(deploy['error']), 'evidence': scrub(deploy['error'])}
    if outcome in ('stopped', 'rejected', 'needs owner'):
        return {'cause': 'request', 'signature': outcome, 'evidence': ''}
    return {'cause': 'unknown', 'signature': signature_of(error) if error else '', 'evidence': scrub(error + '\n\n' + log)}


def sh(command, cwd=None, timeout=1800, env=None):
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    return done.returncode, (done.stdout + done.stderr)[-4000:]


def changed(workspace):
    _, out = sh(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=workspace)
    return sorted({line[3:].split(' -> ')[-1] for line in out.splitlines() if line.strip()})


def test_modules(files):
    return ['tests.' + Path(f).stem for f in files if re.fullmatch(r'tests/test_\w+\.py', f)]


def scope_gate(files):
    if not files:
        return 'the fix changed nothing'
    if not test_modules(files):
        return 'no test module under tests/ was added or changed'
    if not any(not f.startswith('tests/') for f in files):
        return 'only tests changed: no fix'
    touched = [f for f in files if PROTECTED.match(f)]
    return f'protected paths changed: {", ".join(touched)}' if touched else None


def suite_command(tree, modules, python='python'):
    """The suite as ops/check.sh runs it (discover -s tests, the tree on PYTHONPATH; tests/ is no package)."""
    args = ' '.join(modules) if modules else 'discover -s tests'
    # the verdict is the exit status: tests print their own lines (2026-12-12: "SURVIVED ..." lines after the summary
    # hid its OK from a tail); the output kept is the failing tests' names and the summary
    return (f'cd {tree} && PYTHONPATH={tree} PYTHONDONTWRITEBYTECODE=1 {python} -m unittest {args} > /tmp/suite.log 2>&1; '
            "rc=$?; grep -E '^(FAIL|ERROR):|^Ran |^OK|^FAILED' /tmp/suite.log | tail -30; exit $rc")


def unittest_in_docker(tree, modules):
    """The suite as the owner runs it, with jq (so the issue loop's tests run). Returns (passed, tail)."""
    command = ('apt-get -qq update >/dev/null 2>&1 && apt-get -qq install -y jq >/dev/null 2>&1; useradd -m t; '
               'cp -r /src /tmp/w && chown -R t /tmp/w && su t -s /bin/bash -c "$0"')
    code, out = sh(['docker', 'run', '--rm', '-v', f'{tree}:/src:ro', 'python:3.12', 'bash', '-c', command,
                    suite_command('/tmp/w', modules)], timeout=2400)
    return code == 0, out


def red_green_gate(workspace, files, run_tests=unittest_in_docker):
    modules = test_modules(files)
    with tempfile.TemporaryDirectory() as base:
        shutil.copytree(workspace, base, dirs_exist_ok=True)
        sh(['git', 'checkout', '-q', '--', '.'], cwd=base)
        sh(['git', 'clean', '-qfd'], cwd=base)
        for f in files:
            if f.startswith('tests/'):
                shutil.copy2(Path(workspace) / f, Path(base) / f)
        failed_before, before = run_tests(base, modules)
    if failed_before:
        return f'the new tests already pass on main, so they do not reproduce the failure:\n{before}'
    passed, after = run_tests(workspace, modules)
    return None if passed else f'the new tests fail with the fix:\n{after}'


def suite_gate(workspace, run_tests=unittest_in_docker):
    passed, out = run_tests(workspace, [])
    return None if passed else f'the suite fails with the fix:\n{out}'


def review_gate(workspace, signature, evidence, codex):
    # the whole diff: sh() keeps only an output's last 4000 characters, so an 8 KB fix reached the review without its
    # change to the code, only its tests (2026-12-13, gflo#2)
    diff = subprocess.run(['git', 'diff', '--no-color', 'HEAD'], cwd=workspace, capture_output=True, text=True, timeout=60).stdout
    untracked = [f for f in changed(workspace) if not sh(['git', 'ls-files', '--error-unmatch', f], cwd=workspace)[0] == 0]
    for f in untracked:
        diff += f'\n--- new file {f}\n' + (Path(workspace) / f).read_text(errors='replace')[:6000]
    answer = codex('ro', workspace, REVIEW.format(signature=signature, evidence=evidence[:6000], diff=diff[:30000] + ('\n[the diff is longer: cut at 30000 characters]' if len(diff) > 30000 else '')))
    try:
        verdict = json.loads(re.sub(r'^```\w*\n|\n```$', '', answer.strip()))
    except ValueError:
        return f'the review gave no verdict: {answer[:300]}'
    if verdict.get('weakens_safeguard') is not False:
        return f'the review found a weakened safeguard: {verdict.get("reason", "")}'
    if verdict.get('copies_evidence') is not False:
        return f'the review found evidence copied into the public repository: {verdict.get("reason", "")}'
    if verdict.get('approve') is not True:
        return f'the review did not approve: {verdict.get("reason", "")}'
    if verdict.get('evidenced') is not True:
        # gflo#1, 2026-12-13: a verified fix for a "trickling response" the run never showed (its worker was mid-turn)
        return f'the review found no sign in the evidence of the mechanism the change fixes: {verdict.get("reason", "")}'
    return None


def codex_box(mode, workspace, prompt, minutes=40):
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'prompt.txt').write_text(prompt)
        code, out = sh([str(BOX), mode, str(workspace), str(Path(tmp) / 'prompt.txt'), str(Path(tmp) / 'last.md'), str(minutes)],
                       timeout=minutes * 60 + 300)
        if code:
            raise RuntimeError(f'codex: {out[-600:]}')
        return (Path(tmp) / 'last.md').read_text()


def patch_of(workspace):
    sh(['git', 'add', '-A'], cwd=workspace)
    return subprocess.run(['git', 'diff', '--cached', '--binary', 'HEAD'], cwd=workspace, capture_output=True, text=True).stdout


def heal(workspace, signature, evidence, issue, out, *, codex=codex_box, run_tests=unittest_in_docker):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    result = {'signature': signature, 'issue': issue, 'outcome': 'failed', 'reason': None, 'files': [],
              'base': sh(['git', 'rev-parse', 'HEAD'], cwd=workspace)[1].strip()}
    try:
        result['explanation'] = codex('rw', workspace, FIX.format(signature=signature, issue=issue, evidence=evidence[:12000]))[-2000:]
        files = changed(workspace)
        result['files'] = files
        for gate in (lambda: scope_gate(files), lambda: red_green_gate(workspace, files, run_tests),
                     lambda: suite_gate(workspace, run_tests), lambda: review_gate(workspace, signature, evidence, codex)):
            problem = gate()
            if problem:
                result['reason'] = problem[-2000:]
                return result
        (out / 'fix.patch').write_text(patch_of(workspace))
        kind = FACTORY_ERRORS.search(signature)
        # the code it fixed, not its docs (2026-12-13: "EngineError in docs/operations.md" for a fix to ops/factory/engine.py)
        others = [f for f in files if not f.startswith('tests/')]
        code = next((f for f in others if not f.startswith('docs/') and not f.endswith('.md')), others[0])
        result['title'] = f'{kind.group(1) if kind else "factory failure"} in {code}'  # the public commit says no more
        result['outcome'] = 'verified'
        return result
    except Exception as error:  # recorded for the controller, never raised
        result['reason'] = f'{type(error).__name__}: {error}'[-1500:]
        return result
    finally:
        (out / 'heal.json').write_text(json.dumps(result, indent=1) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    c = sub.add_parser('classify')
    c.add_argument('--run', required=True)
    r = sub.add_parser('run')
    r.add_argument('--workspace', required=True)
    r.add_argument('--signature', required=True)
    r.add_argument('--evidence', required=True)
    r.add_argument('--issue', required=True)
    r.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    if args.command == 'classify':
        print(json.dumps(classify(args.run)))
    else:
        print(json.dumps(heal(args.workspace, args.signature, Path(args.evidence).read_text(), args.issue, args.out)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
