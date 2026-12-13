"""Plan a change as atoms (gflo/atoms.py) with the hosted master, for the change queue.

  atoms.py plan --repo DIR --goal FILE --out PLAN.json [--box ops/factory/codex_box.sh]
      Codex reads DIR read-only (codex_box.sh ro; GFLO_EXTERNAL_IMAGE should hold the project's dependencies so it can
      run the tests) and answers with atoms; a malformed answer is asked again once with the problem.
  atoms.py spec --plan PLAN.json --repo DIR --out SPEC.json [--pytest-args ARGS]
      The queue spec for `python -m gflo queue run SPEC.json --out DIR`.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo import atoms  # noqa: E402

BOX = Path(__file__).resolve().parent / 'codex_box.sh'


def plan(repo, goal, out, *, box=BOX, minutes=40, run=subprocess.run):
    prompt = atoms.PLAN + '\n\nThe goal:\n\n' + goal.strip()
    problem = None
    with tempfile.TemporaryDirectory(prefix='gflo-atoms-') as directory:
        for round_ in (1, 2):
            text = prompt + (f'\n\nYour previous answer was not usable: {problem}. Answer again with the corrected JSON object.'
                             if problem else '')
            prompt_file, last = Path(directory) / f'prompt-{round_}.txt', Path(directory) / f'last-{round_}.md'
            prompt_file.write_text(text)
            done = run([str(box), 'ro', str(Path(repo).resolve()), str(prompt_file), str(last), str(minutes)],
                       capture_output=True, text=True)
            if done.returncode != 0:
                raise RuntimeError(f'the planner failed: {done.stderr[-600:]}')
            try:
                answer = atoms.parse_plan(last.read_text())
                problem = atoms.check_atoms(answer, repo)
            except ValueError as error:
                problem = str(error)
            if not problem:
                Path(out).write_text(json.dumps(answer, indent=1) + '\n')
                return answer
    raise RuntimeError(f'the planner gave no usable atoms: {problem}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan')
    p.add_argument('--repo', required=True)
    p.add_argument('--goal', required=True, help='file with the goal text')
    p.add_argument('--out', required=True)
    p.add_argument('--box', default=str(BOX))
    p.add_argument('--minutes', type=int, default=40)
    s = sub.add_parser('spec')
    s.add_argument('--plan', required=True)
    s.add_argument('--repo', required=True)
    s.add_argument('--out', required=True)
    s.add_argument('--pytest-args', default='tests')
    args = parser.parse_args(argv)
    if args.command == 'plan':
        answer = plan(args.repo, Path(args.goal).read_text(), args.out, box=args.box, minutes=args.minutes)
        print(json.dumps({'atoms': [a['id'] for a in answer['atoms']], 'not_covered': answer.get('not_covered', [])}, indent=1))
    else:
        spec = atoms.queue_spec(json.loads(Path(args.plan).read_text()), args.repo, pytest_args=args.pytest_args)
        Path(args.out).write_text(json.dumps(spec, indent=1) + '\n')
        print(args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
