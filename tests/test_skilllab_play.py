"""Skills lab builds gallery (ops/skilllab/play.py) and live rows of running cells (view.py)."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'skilllab'))

import play  # noqa: E402
import view  # noqa: E402


def trial(cell_dir, task, name, score, app=True):
    """One finished Harbor trial of a build task in a running cell (task marked done)."""
    job = cell_dir / 'jobs' / task / '2026-12-14__12-00-00'
    t = job / name
    (t / 'agent').mkdir(parents=True)
    job.joinpath('job.log').write_text('')
    t.joinpath('trial.log').write_text('')
    t.joinpath('result.json').write_text(json.dumps({
        'task_name': f'skilllab-build/{task}', 'trial_name': name,
        'verifier_result': {'rewards': {'api': score, 'page': score}},
        'agent_result': {'n_input_tokens': 100, 'n_output_tokens': 10},
        'agent_execution': {'started_at': '2026-12-14T10:00:00Z', 'finished_at': '2026-12-14T10:05:00Z'}}))
    t.joinpath('agent', 'trajectory.json').write_text(json.dumps({'steps': [{'source': 'agent', 'tool_calls': []}]}))
    if app:
        (t / 'artifacts' / 'workspace' / 'app').mkdir(parents=True)
        t.joinpath('artifacts', 'workspace', 'app', 'index.html').write_text('<h1>game</h1>')
    (cell_dir / 'done').mkdir(exist_ok=True)
    cell_dir.joinpath('done', task).write_text('')


class Builds(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        self.cell = self.lab / 'runs' / 'build1-search-none'
        self.cell.mkdir(parents=True)
        tasks = self.lab / 'lists' / 'build1-search.txt'
        tasks.parent.mkdir()
        tasks.write_text('tetris\nsnake\n')
        self.cell.joinpath('cell.json').write_text(json.dumps({'arm': 'none', 'tasks': str(tasks), 'k': 3, 'model': 'qwen4-35b',
                                                               'started': '2026-12-14T10:00:00+02:00'}))
        self.cell.joinpath('harbor.log').write_text('running\n')
        trial(self.cell, 'tetris', 'tetris__AbC', 0.5)
        trial(self.cell, 'tetris', 'tetris__NoApp', 1.0, app=False)

    def test_a_running_cell_shows_the_rows_of_its_finished_tasks(self):
        c = view.cells(self.lab)[0]
        self.assertTrue(c['live'])
        self.assertEqual(len(c['rows']), 2)
        self.assertEqual((c['tasks_done'], c['tasks_total']), (1, 2))
        self.assertIsNotNone(c['eta'])

    def test_builds_list_each_run_with_its_score_and_app(self):
        b = {x['trial']: x for x in play.builds(self.lab)}
        self.assertEqual(b['tetris__AbC']['task'], 'tetris')
        self.assertEqual(b['tetris__AbC']['score'], 0.5)
        self.assertTrue(b['tetris__AbC']['app'])
        self.assertFalse(b['tetris__NoApp']['app'])
        page = play.gallery(list(b.values()))
        self.assertIn('href="/build1-search-none/tetris__AbC/"', page)
        self.assertIn('no app saved', page)

    def test_only_a_runs_own_app_directory_is_served(self):
        self.assertIsNotNone(play.app_dir(self.lab, 'build1-search-none', 'tetris__AbC'))
        for cell, name in (('..', 'tetris__AbC'), ('build1-search-none', '..'), ('build1-search-none', '*'),
                           ('build1-search-none', 'tetris__NoApp'), ('a/b', 'tetris__AbC')):
            self.assertIsNone(play.app_dir(self.lab, cell, name), (cell, name))

    def get(self, path):
        h = play.handler(self.lab).__new__(play.handler(self.lab))
        h.path, h.wfile, h.request_version = path, io.BytesIO(), 'HTTP/1.1'
        sent = {}
        h.send_response = lambda code, *a: sent.setdefault('code', code)
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        h.do_GET()
        return sent.get('code'), h.wfile.getvalue()

    def test_the_server_serves_the_app_and_nothing_outside_it(self):
        self.assertEqual(self.get('/build1-search-none/tetris__AbC/'), (200, b'<h1>game</h1>'))
        self.assertEqual(self.get('/build1-search-none/tetris__AbC/index.html')[0], 200)
        self.assertEqual(self.get('/build1-search-none/tetris__AbC/../../cell.json')[0], 404)
        self.assertEqual(self.get('/build1-search-none/tetris__AbC/%2e%2e/result.json')[0], 404)
        self.assertEqual(self.get('/build1-search-none/tetris__AbC')[0], 301)
        code, body = self.get('/')
        self.assertEqual(code, 200)
        self.assertIn(b'tetris', body)


if __name__ == '__main__':
    unittest.main()
