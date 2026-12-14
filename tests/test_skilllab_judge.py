"""AI judge for skills-lab runs (unit 31): blind to the arm, every rubric point marked, malformed answers never scored,
resumable, paired comparison by task."""
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import judge  # noqa: E402

RUBRIC = """## Must-do
- Produce the report.
- Match the counts.

## Must-avoid
- Do not invent IDs.

## Best-practice
- Reuse the stable ID.
"""


def setup(n_trials=2):
    root = Path(tempfile.mkdtemp())
    task = root / 'suite' / 'task_x'
    (task / 'tests').mkdir(parents=True)
    task.joinpath('instruction.md').write_text('Write report.md for skill arm none.')
    task.joinpath('tests', 'rubric.md').write_text(RUBRIC)
    job = root / 'job'
    rows = []
    for i in range(n_trials):
        t = job / f'task_x__{i}'
        (t / 'artifacts' / 'workspace').mkdir(parents=True)
        (t / 'artifacts' / 'logs').mkdir()
        t.joinpath('artifacts', 'logs', 'agent.log').write_text('SKILL.md opened by waydriver-lite')
        t.joinpath('artifacts', 'workspace', 'report.md').write_text(f'report {i}')
        t.joinpath('result.json').write_text('{}')
        rows.append({'trial': t.name, 'task': 'skill2env/task_x', 'arm': 'way' if i % 2 else 'none'})
    return root, job, rows


class Grade(unittest.TestCase):
    def test_the_judge_sees_only_the_request_and_the_produced_files_and_every_point_is_scored(self):
        root, job, rows = setup()
        seen = []

        def launch(prompt, workspace, out, **kw):
            files = sorted(str(p.relative_to(workspace)) for p in Path(workspace).rglob('*') if p.is_file())
            seen.append((prompt, files))
            return {'text': 'Here: {"must_do": [1, 0], "must_avoid": [0], "best_practice": [1]}'}

        out = root / 'judge.jsonl'
        self.assertEqual(judge.grade([job], root / 'suite', rows, out, launch=launch), 2)
        prompt, files = seen[0]
        self.assertEqual(files, ['instruction.md', 'produced/workspace/report.md'])
        self.assertNotIn('way', prompt)
        self.assertIn('2. Match the counts.', prompt)
        entries = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual({e['judge'] for e in entries}, {round((0.5 + 1 + 1) / 3, 4)})
        self.assertEqual(judge.grade([job], root / 'suite', rows, out, launch=launch), 0)  # resumes: nothing left

    def test_a_malformed_or_failed_answer_is_recorded_unscored(self):
        root, job, rows = setup()
        answers = iter([{'text': '{"must_do": [1], "must_avoid": [0], "best_practice": [1]}'}, RuntimeError('login expired')])

        def launch(*args, **kw):
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return a

        out = root / 'judge.jsonl'
        judge.grade([job], root / 'suite', rows, out, launch=launch)
        entries = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual([e['judge'] for e in entries], [None, None])
        self.assertEqual(sorted(e['error'] for e in entries), ['login expired', 'unparsed'])

    def test_the_call_limit_holds(self):
        root, job, rows = setup(4)
        calls = judge.grade([job], root / 'suite', rows, root / 'j.jsonl', limit=3,
                            launch=lambda *a, **k: {'text': '{"must_do":[1,1],"must_avoid":[0],"best_practice":[1]}'})
        self.assertEqual(calls, 3)


class Compare(unittest.TestCase):
    def test_paired_by_task(self):
        entries = []
        for t in range(10):
            for k in range(2):
                entries.append({'arm': 'none', 'task': f't{t}', 'judge': 0.5, 'model': 'm'})
                entries.append({'arm': 'way', 'task': f't{t}', 'judge': 0.7, 'model': 'm'})
        result = judge.compare(entries, 'way')
        self.assertAlmostEqual(result['diff'], 0.2)
        self.assertGreater(result['low90'], 0)


if __name__ == '__main__':
    unittest.main()


class Exit(unittest.TestCase):
    def test_a_round_where_every_call_failed_exits_75_so_the_runner_does_not_count_it(self):
        root, job, rows = setup()
        (root / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        failing = lambda *a, **k: {'text': '', 'error': 'codex exit 1'}  # e.g. the account's usage limit
        with unittest.mock.patch.object(judge, 'hosted_launch', failing, create=True):
            with self.assertRaises(SystemExit) as stop:
                judge.main(['grade', str(job), '--suite', str(root / 'suite'), '--rows', str(root / 'rows.jsonl'),
                            '--out', str(root / 'j.jsonl')])
        self.assertEqual(stop.exception.code, 75)

    def test_a_round_with_a_graded_run_exits_normally(self):
        root, job, rows = setup()
        (root / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        ok = lambda *a, **k: {'text': '{"must_do":[1,1],"must_avoid":[0],"best_practice":[1]}'}
        with unittest.mock.patch.object(judge, 'hosted_launch', ok, create=True):
            judge.main(['grade', str(job), '--suite', str(root / 'suite'), '--rows', str(root / 'rows.jsonl'),
                        '--out', str(root / 'j.jsonl')])
