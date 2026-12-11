"""The repeat comparison of the features gate and job 146 around it, run against good and bad fake results."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from ops.benchmark import gate_repeats

ROOT = Path(__file__).resolve().parents[1]
TASKS = ('a', 'b', 'c', 'd', 'e', 'f')


def run_rows(good, false_accepts=(), unscored=(), tasks=TASKS):
    return [{'commit': t, 'arm': 'single', 'scored': t not in unscored, 'hidden_pass': t in good,
             'delivered': t in good, 'false_accept': t in false_accepts} for t in tasks]


class CompareTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root, self.made = Path(directory.name), 0

    def out(self, rows):
        self.made += 1
        path = self.root / str(self.made) / 'features'
        path.mkdir(parents=True)
        (path / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        return path.parent

    def compare(self, base, new):
        return gate_repeats.compare([self.out(r) for r in base], [self.out(r) for r in new], 6)

    def test_adopts_when_as_much_is_delivered_with_fewer_false_accepts(self):
        result = self.compare([run_rows('abcd', 'e')] * 2, [run_rows('abcde')] * 2)
        self.assertEqual(result['verdict'], 'adopt')
        self.assertEqual((result['arms']['base']['delivered'], result['arms']['new']['false_accepts']), ([4, 4], [0, 0]))
        self.assertAlmostEqual(result['diff'], 0.167)

    def test_keeps_the_base_on_fewer_deliveries_or_no_fewer_false_accepts(self):
        self.assertEqual(self.compare([run_rows('abcd', 'e')], [run_rows('abc')])['verdict'], 'keep base')
        self.assertEqual(self.compare([run_rows('abcd')], [run_rows('abcdef')])['verdict'], 'keep base')

    def test_a_false_accept_never_counts_as_delivered(self):
        result = self.compare([run_rows('abcdef', 'f')], [run_rows('abcde')])
        self.assertEqual(result['arms']['base']['delivered'], [5])

    def test_missing_data_is_incomplete(self):
        good = run_rows('abcd')
        for base, new in (([good], [run_rows('abcd', unscored='f')]), ([good], [good[:5]]), ([good[:5]], [good[:5]]),
                          ([good, good], [good]), ([good], [run_rows('abcd', tasks=('a', 'b', 'c', 'd', 'e', 'z'))]),
                          ([good], [[]]), ([good], [[{k: v for k, v in r.items() if k != 'scored'} for r in good]])):
            self.assertEqual(self.compare(base, new)['verdict'], 'incomplete')

    def test_a_run_that_wrote_nothing_is_incomplete(self):
        result = gate_repeats.compare([self.out(run_rows('abcd'))], [self.root / 'nothing'], 6)
        self.assertEqual(result['verdict'], 'incomplete')


FAKE_GATE = '''import json, os, pathlib, sys
from pathlib import Path
def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
if __name__ == '__main__':
    out, config = Path(sys.argv[3]), json.loads(Path(sys.argv[sys.argv.index('--config') + 1]).read_text())
    with open(os.environ['RAN'], 'a') as log:
        log.write(json.dumps([out.name, config]) + '\\n')
    if out.name == os.environ.get('CRASH'):
        sys.exit(1)
    good = 'abcde' if config.get('review_model') else 'abcd'
    (out / 'features').mkdir()
    tasks = 'abcde' if out.name == os.environ.get('SHORT') else 'abcdef'
    (out / 'features' / 'results.jsonl').write_text(''.join(json.dumps({'commit': t, 'arm': 'single', 'scored': True,
        'delivered': t in good, 'hidden_pass': t in good, 'false_accept': not config.get('review_model') and t == 'e'}) + '\\n' for t in tasks))
'''


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class Job146(unittest.TestCase):
    def run_job(self, router_log='', gpu=0, **extra):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code, bin_dir = home / 'code', home / 'bin'
            (code / 'ops' / 'benchmark').mkdir(parents=True)
            (code / 'ops' / 'models').mkdir()
            bin_dir.mkdir()
            for name in ('queue_lib.sh', 'gate_repeats.py'):
                shutil.copy(ROOT / 'ops' / 'benchmark' / name, code / 'ops' / 'benchmark' / name)
            shutil.copy(ROOT / 'ops' / 'models' / 'registry.json', code / 'ops' / 'models' / 'registry.json')
            (code / 'ops' / 'benchmark' / 'gate.py').write_text(FAKE_GATE)
            (home / 'rolebench').mkdir()
            (home / 'rolebench' / 'base.json').write_text(json.dumps({'endpoint': 'http://127.0.0.1:1', 'model': 'unset'}))
            (home / 'router.log').write_text(router_log)
            (bin_dir / 'docker').write_text(f'#!/bin/sh\ncase $1 in exec) exit {gpu};; logs) cat {home}/router.log;; esac\n')
            (bin_dir / 'sleep').write_text('#!/bin/sh\nexit 0\n')
            for stub in ('docker', 'sleep'):
                (bin_dir / stub).chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            job = home / '146.sh'
            job.write_text((ROOT / 'ops/benchmark/jobs/u25/146-features-repeats.sh').read_text().replace('__CODE__', str(code)))
            ran = home / 'ran'
            ran.touch()
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', RAN=str(ran),
                       GFLO_QUEUE=str(home / 'queue'), **extra)
            done = subprocess.run(['bash', str(job)], env=env, capture_output=True, text=True, timeout=120)
            return done.returncode, done.stdout + done.stderr, [json.loads(line) for line in ran.read_text().splitlines()]

    def test_runs_alternate_and_only_the_reviewer_differs(self):
        rc, log, ran = self.run_job()
        self.assertEqual(rc, 0, log)
        self.assertIn('"verdict": "adopt"', log)
        self.assertEqual([name for name, _ in ran], ['self-1', 'mix-1', 'self-2', 'mix-2', 'self-3', 'mix-3'])
        own, mixed = ran[0][1], ran[1][1]
        self.assertEqual({k for k in set(own) | set(mixed) if own.get(k) != mixed.get(k)}, {'review_model', 'review_reasoning'})
        registry = json.loads((ROOT / 'ops/models/registry.json').read_text())['models']
        self.assertEqual(mixed['review_reasoning'], registry[mixed['review_model']].get('reasoning', 'medium'))

    def test_a_crashed_short_or_cpu_run_fails_the_job(self):
        self.assertNotEqual(self.run_job(CRASH='mix-2')[0], 0)
        rc, log, _ = self.run_job(SHORT='self-3')
        self.assertNotEqual(rc, 0, log)
        self.assertIn('incomplete', log)
        self.assertNotEqual(self.run_job(router_log='no usable GPU found\n')[0], 0)

    def test_a_lost_gpu_stops_before_any_run(self):
        rc, _, ran = self.run_job(gpu=1)
        self.assertEqual((rc, ran), (90, []))


if __name__ == '__main__':
    unittest.main()
