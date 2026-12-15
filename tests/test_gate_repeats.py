"""The repeat comparison of the features gate, run against good and bad fake results."""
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


if __name__ == '__main__':
    unittest.main()
