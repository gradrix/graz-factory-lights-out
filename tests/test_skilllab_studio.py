import tempfile
import unittest
from pathlib import Path
from ops.skilllab.studio import Studio


class StudioTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Studio(Path(tmp.name), models=[dict(name='qwen4-35b', available=True)])

    def test_release(self):
        s = self.s
        v = s.action(dict(action='save', name='demo', text='Write yes'))['id']
        opts = dict(skill='demo', model='qwen4-35b', version=v, action='release')
        for heldout in (False, True):
            cases = [dict(name='test', kind='positive', prompt='test '+str(heldout),
                          required=['yes'], forbidden=[])]
            suite = s.action(dict(action='freeze', name='test', cases=cases, heldout=heldout))['id']
            opts['job'] = s.action(dict(action='queue', skill='demo', versions=[v], models=['qwen4-35b'],
                                        suite=suite, priority='batch', budget=5000, repeats=2))['id']
            with self.assertRaises(ValueError):
                s.action(opts)
            def fake(job, progress):
                return dict(rows=[], summary=[dict(model='qwen4-35b', arm=v, diff=1, score=1, errors=0)])
            s.step(fake)
        s.action(opts)
        self.assertEqual(len(s.state()['releases']), 1)
        self.assertEqual((s.root/'published/qwen4-35b/demo/SKILL.md').read_text(), 'Write yes')

    def test_schedule(self):
        from datetime import datetime
        from unittest.mock import patch
        from ops.skilllab import discovery
        proposal = dict(name='demo', text='Write yes', cases=discovery.generate('Write yes'))
        clock = datetime(2026, 12, 14, 2)
        with patch.object(discovery, 'discover', return_value=[proposal]):
            self.s.schedule(clock)
            self.assertFalse(self.s.index['jobs'])
            self.s.action(dict(action='automate', enabled=True, models=['qwen4-35b'], budget=32768))
            self.s.schedule(clock)
            self.s.schedule(clock)
            jobs = self.s.index['jobs']
            self.assertEqual([j['heldout'] for j in jobs], [True, False])
            self.assertEqual(sum(j['budget'] for j in jobs), 32768)

    def test_restore_and_private_network_access(self):
        for text in ('A', 'B', 'A'):
            self.s.action(dict(action='save', name='restore', text=text))
        self.assertEqual([v['text'] for v in self.s.index['skills'][0]['versions']], ['A', 'B'])
        from ops.skilllab.studio_http import Endpoints
        from unittest.mock import Mock
        endpoints = Endpoints(self.s.lab, lambda: {}, start=False)
        h = Mock(command='GET', path='/studio/state', headers={})
        endpoints.handle(h)
        h.send_response.assert_called_once_with(200)

    def test_http_starts_worker(self):
        from unittest.mock import patch
        from ops.skilllab.studio_http import Endpoints
        with patch('ops.skilllab.studio_http.threading.Thread') as thread:
            endpoints = Endpoints(self.s.lab, lambda: {})
            thread.assert_called_once_with(target=endpoints.studio.worker, daemon=True)
            thread.return_value.start.assert_called_once()


class RestartTest(unittest.TestCase):
    def test_a_job_cut_by_a_restart_is_queued_again_twice_then_fails(self):
        import json
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        jobs = [dict(id='a', status='running', rows=[{'x': 1}]),
                dict(id='b', status='failed', error='Interrupted by restart. Review partial results before retrying.'),
                dict(id='c', status='failed', error='ValueError during execution')]
        (root / 'studio').mkdir()
        (root / 'studio' / 'index.json').write_text(json.dumps(dict(skills=[], suites=[], jobs=jobs, releases=[], automation=False, seen=[])))
        s = Studio(root, models=[])
        got = {j['id']: (j['status'], j.get('rows')) for j in s.index['jobs']}
        self.assertEqual(got, {'a': ('queued', []), 'b': ('queued', []), 'c': ('failed', None)})
        for _ in range(2):
            for j in s.index['jobs']:
                if j['id'] == 'a':
                    j['status'] = 'running'
            s.commit()
            s = Studio(root, models=[])
        self.assertEqual(next(j for j in s.index['jobs'] if j['id'] == 'a')['status'], 'failed')


class BenchmarkedTest(unittest.TestCase):
    def test_studio_lists_the_pinned_upstream_stacks_with_their_source(self):
        from ops.skilllab.studio import benchmarked
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = {s['arm']: s for s in benchmarked(Path(tmp.name))}
        self.assertTrue({'sflo', 'sflo-new', 'sflo-open', 'matt'} <= set(out))
        self.assertNotIn('build-verify', out)  # our own lab skills are in Studio's library already
        self.assertEqual(out['matt']['source'], 'https://github.com/mattpocock/skills')
        self.assertEqual(out['matt']['commit'], '9169c92')
        self.assertEqual(out['sflo-open']['skills'], 5)
        self.assertEqual(out['matt']['results'], [])

    def test_a_running_cell_without_rows_yet_does_not_break_studio(self):
        from ops.skilllab.studio import benchmarked
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cell = Path(tmp.name) / 'runs' / 'search24-search-sflo-open'
        cell.mkdir(parents=True)
        (cell / 'cell.json').write_text('{"arm": "sflo-open"}')
        out = {s['arm']: s for s in benchmarked(Path(tmp.name))}
        self.assertIn('sflo-open', out)
