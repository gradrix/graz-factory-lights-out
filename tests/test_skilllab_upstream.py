"""Skill source watching (ops/skilllab/upstream.py): a changed watched skill set becomes a regression experiment."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import labplan  # noqa: E402
import upstream  # noqa: E402

PINNED = ROOT / 'ops' / 'skills' / 'matt'


class Repo:
    """A fake remote: commits are directory snapshots."""
    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        self.sha = None
        self.snaps = {}

    def commit(self, sha, files):
        d = self.root / sha
        for rel, text in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text)
        self.snaps[sha] = d
        self.sha = sha

    def head(self, url):
        return self.sha

    def fetch(self, url, sha, dest):
        if not dest.exists():
            shutil.copytree(self.snaps[sha], dest)
        return dest


def matt_files(extra=''):
    """Our pinned matt copy laid out as upstream has it (plus an agents/ stub the hash ignores)."""
    files = {}
    for name in ('tdd', 'code-review', 'research', 'to-tickets'):
        for p in (PINNED / name).rglob('*'):
            if p.is_file():
                files[f'skills/engineering/{name}/{p.relative_to(PINNED / name)}'] = p.read_text()
        files[f'skills/engineering/{name}/agents/openai.yaml'] = 'stub'
    files['skills/engineering/tdd/SKILL.md'] += extra
    return files


CONFIG = {'every_s': 3600, 'bench': {'base': 'build1', 'lane': 'build', 'priority': 1}, 'sources': [
    {'name': 'matt-skills', 'url': 'https://example/matt', 'watch': [
        {'arm': 'matt', 'pinned': 'matt', 'paths': ['skills/engineering/tdd', 'skills/engineering/code-review',
                                                     'skills/engineering/research', 'skills/engineering/to-tickets']}]},
    {'name': 'own-skills', 'url': 'https://example/own', 'each': 'skills'}]}


class Upstream(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        labplan.save(self.lab, {'name': 'build1', 'arms': ['matt'], 'n': 5, 'k': 3, 'stage': 'search',
                                'suite': '/suites/build-lite-v1', 'lane': 'build', 'heldout_is_replication': True})
        self.matt, self.own = Repo(), Repo()
        self.own.commit('o1', {'skills/build-verify/SKILL.md': 'v1'})

    def run_check(self, now, force=True):
        def head(url):
            return (self.matt if 'matt' in url else self.own).head(url)

        def fetch(url, sha, dest):
            return (self.matt if 'matt' in url else self.own).fetch(url, sha, dest)
        return upstream.check(self.lab, CONFIG, now=now, force=force, head=head, fetch_=fetch)

    def test_an_unchanged_upstream_queues_nothing_and_a_change_queues_a_regression_experiment(self):
        self.matt.commit('a' * 40, matt_files())
        state = self.run_check(1000)
        self.assertEqual(state['events'], [])
        self.assertEqual(state['arms']['matt']['arm'], 'matt')            # baseline: our pinned copy
        self.assertEqual(state['arms']['own-build-verify']['commit'], 'o1')  # own skills: the version found
        self.matt.commit('b' * 40, matt_files(extra='\nNew rule.\n'))
        state = self.run_check(2000)
        [ev] = state['events']
        self.assertEqual((ev['variant'], ev['previous'], ev['experiment']), ('matt~bbbbbbb', 'matt', 'up-matt-bbbbbbb'))
        x = json.loads((self.lab / 'experiments' / 'up-matt-bbbbbbb.json').read_text())
        self.assertEqual(x['arms'], ['matt~bbbbbbb', 'matt'])
        self.assertEqual((x['lane'], x['suite'], x['heldout_is_replication']), ('build', '/suites/build-lite-v1', True))
        self.assertEqual(x['reuse']['search:none'], str(self.lab / 'runs' / 'build1-search-none'))
        self.assertEqual(x['reuse']['search:matt'], str(self.lab / 'runs' / 'build1-search-matt'))
        self.assertTrue((self.lab / 'variants' / 'matt~bbbbbbb' / 'tdd' / 'SKILL.md').read_text().endswith('New rule.\n'))
        self.assertFalse((self.lab / 'variants' / 'matt~bbbbbbb' / 'tdd' / 'agents').exists())
        # the planner runs only the new version: none and the old version come from the bench experiment's cells
        action = labplan.next_action(self.lab, x)
        self.assertEqual((action['arm'], action['out']), ('none', str(self.lab / 'runs' / 'build1-search-none')))

    def test_revision_inherits_model_and_cannot_promote(self):
        path = self.lab/'experiments/build1.json'
        labplan.save(self.lab, dict(json.loads(path.read_text()), model='local-model'))
        self.matt.commit('b'*40, matt_files(extra='Changed'))
        state = self.run_check(1000)
        run = json.loads((self.lab/'experiments/up-matt-bbbbbbb.json').read_text())
        self.assertEqual(run['model'],'local-model')
        self.assertTrue(run['research_only'] and run['requires_fingerprint'])
        self.assertEqual(state['events'][0]['previous_commit'],'pinned')

    def test_a_later_change_is_compared_with_the_previous_upstream_version(self):
        self.matt.commit('a' * 40, matt_files(extra='\nOne.\n'))
        self.run_check(1000)
        self.matt.commit('c' * 40, matt_files(extra='\nTwo.\n'))
        state = self.run_check(2000)
        ev = state['events'][-1]
        self.assertEqual(ev['previous'], 'matt~aaaaaaa')
        x = json.loads((self.lab / 'experiments' / 'up-matt-ccccccc.json').read_text())
        self.assertEqual(x['reuse']['search:matt~aaaaaaa'], str(self.lab / 'runs' / 'up-matt-aaaaaaa-search-matt~aaaaaaa'))
        self.assertEqual(x['skills']['matt~aaaaaaa'], str(self.lab / 'variants' / 'matt~aaaaaaa'))

    def test_checks_are_spaced_and_errors_are_recorded(self):
        self.matt.commit('a' * 40, matt_files())
        self.run_check(1000)
        self.matt.commit('d' * 40, matt_files(extra='x'))
        self.assertEqual(self.run_check(1500, force=False)['events'], [])  # within every_s: not read
        self.assertEqual(len(self.run_check(5000, force=False)['events']), 1)
        broken = upstream.check(self.lab, CONFIG, now=99999, force=True, head=lambda url: (_ for _ in ()).throw(OSError('offline')))
        self.assertIn('offline', broken['sources']['matt-skills']['error'])


if __name__ == '__main__':
    unittest.main()


class Versions(unittest.TestCase):
    def test_a_pinned_skill_page_shows_its_commit_the_newer_version_and_the_text_change(self):
        import skillpage
        lab = Path(tempfile.mkdtemp())
        variant = lab / 'variants' / 'matt~bbbbbbb'
        shutil.copytree(PINNED, variant, ignore=shutil.ignore_patterns('LICENSE', 'SOURCE.md'))
        (variant / 'tdd' / 'SKILL.md').write_text((PINNED / 'tdd' / 'SKILL.md').read_text() + 'New rule.\n')
        (lab / 'upstream').mkdir()
        (lab / 'upstream' / 'state.json').write_text(json.dumps({
            'checked': 1000, 'sources': {'matt-skills': {'head': 'b' * 40}},
            'arms': {'matt': {'source': 'matt-skills', 'arm': 'matt~bbbbbbb', 'commit': 'b' * 40, 'experiment': 'up-matt-bbbbbbb'}},
            'events': [{'at': 1000, 'arm': 'matt', 'variant': 'matt~bbbbbbb', 'previous': 'matt', 'experiment': 'up-matt-bbbbbbb'}]}))
        old = skillpage.versions('matt', lab)
        self.assertIn('our pinned copy of <a href="https://github.com/mattpocock/skills/commit/9169c92', old)
        self.assertIn('A newer version exists:</b> <a href="/skill/matt~bbbbbbb">', old)
        self.assertIn('<span class="good">+New rule.</span>', old)
        self.assertIn('compare/9169c92', old)
        new = skillpage.versions('matt~bbbbbbb', lab)
        self.assertIn('This is the newest version the lab has seen', new)
        self.assertEqual(skillpage.versions('build-verify', lab), '')
