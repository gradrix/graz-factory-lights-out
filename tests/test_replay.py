"""Atom replay (ops/factory/replay.py): pick the factory's atoms from where it built them, rerun each under another coder
configuration from its own start commit, compare arms. A fake change queue; real git repositories."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'factory'))
import replay  # noqa: E402

GIT = ['-c', 'user.name=t', '-c', 'user.email=t@t']


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *GIT, *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, message):
    (Path(repo) / name).write_text(message)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', message)
    return git(repo, 'rev-parse', 'HEAD')


class Replay(unittest.TestCase):
    def test_skill_pairs(self):
        from ops.factory.skillbench import benchmark
        out = self.root/'out'
        out.mkdir()
        (out/'atoms.json').write_text(json.dumps(replay.pick(self.root/'changes')))
        coder = out/'config.json'
        coder.write_text(json.dumps(dict(model='qwen4', sampling={})))
        skill = out/'waydriver'
        skill.mkdir()
        (skill/'SKILL.md').write_text('Verify')
        order = []

        def queue(spec, queue_out, config, state, store):
            order.append('skill_file' in json.loads(config.read_text()))
            queue_out.mkdir()
            step = json.loads(spec.read_text())['steps'][0]['id']
            (queue_out/'queue.json').write_text(json.dumps({'done': {step: {'status':'accepted'}}}))
        result = benchmark(out, coder, skill, 2, queue)
        self.assertEqual(order, [False, True, True, False, True, False, False, True])
        self.assertEqual(result['score']['tasks'], 2)
        benchmark(out, coder, skill, 2, queue)
        self.assertEqual(len(order), 8)
        (skill/'SKILL.md').write_text('Changed')
        with self.assertRaises(ValueError):
            benchmark(out, coder, skill, 2, queue)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        engine = self.root / 'changes' / 'o-app-1' / '100' / 'engine'
        integration = engine / 'queue' / 'integration'
        integration.mkdir(parents=True)
        git(self.root, 'init', '-q', str(integration))
        self.base = commit(integration, 'base.txt', 'base')
        commit(integration, 'test_a.py', 'atom test: a')
        self.after_a = commit(integration, 'a.py', 'gflo queue step a')
        self.final = commit(integration, 'test_b.py', 'atom test: b')  # b ran out of attempts after its test commit
        atom = lambda i: {'id': i, 'behaviour': f'do {i}', 'test_path': f'tests/test_{i}.py', 'files': ['a.py']}  # noqa: E731
        (engine / 'queue-spec.json').write_text(json.dumps({'repo': 'x', 'pytest_args': 'tests', 'env': [], 'steps': [
            {'id': i, 'objective': f'do {i}', 'atom': atom(i)} for i in ('a', 'b', 'c')]}))
        (engine / 'queue' / 'queue.json').write_text(json.dumps({'done': {
            'a': {'status': 'accepted', 'attempts': 1, 'commit': self.after_a}, 'b': {'status': 'exhausted', 'attempts': 3}}}))

    def test_each_atom_starts_from_the_commit_it_was_built_on_and_arms_compare(self):
        atoms = replay.pick(self.root / 'changes')
        self.assertEqual([(a['key'].split('/')[-1], a['start']) for a in atoms],
                         [('a', self.base), ('b', git(Path(atoms[0]['integration']), 'rev-parse', f'{self.final}^'))])
        self.assertEqual(atoms[1]['original'], {'status': 'exhausted', 'attempts': 3})
        out = self.root / 'out'
        out.mkdir()
        (out / 'atoms.json').write_text(json.dumps(atoms))
        coder = self.root / 'coder.json'
        coder.write_text(json.dumps({'model': 'm', 'sampling': {'temperature': 1}}))
        seen = []

        def fake_queue(spec, queue_out, config, state, store):
            spec = json.loads(Path(spec).read_text())
            seen.append((git(spec['repo'], 'rev-parse', 'HEAD'), json.loads(Path(config).read_text())['sampling']))
            Path(queue_out).mkdir(parents=True)
            status = 'accepted' if spec['steps'][0]['id'] == 'a' else 'exhausted'
            Path(queue_out, 'queue.json').write_text(json.dumps({'done': {spec['steps'][0]['id']: {'status': status, 'attempts': 2}}}))
        replay.run(out, 'new-s1', coder, seed=1, run_queue=fake_queue)
        self.assertEqual(seen, [(self.base, {'temperature': 1, 'seed': 1}), (atoms[1]['start'], {'temperature': 1, 'seed': 1})])
        replay.run(out, 'new-s1', coder, seed=1, run_queue=fake_queue)  # resumes: nothing left to run
        self.assertEqual(len(seen), 2)
        table = replay.compare(out)
        self.assertEqual(table['new-s1']['atoms'], 2)
        self.assertEqual((table['new-s1']['accepted'], table['new-s1']['first_try']), (1, 0))


if __name__ == '__main__':
    unittest.main()
