"""Unit 25: constrained verdicts, per-model sampling, standings with intervals and the stage cut."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'benchmark'))

from gflo.review import complete, review_schema, validate  # noqa: E402
from gflo.worker import with_sampling  # noqa: E402
import standings  # noqa: E402


class FakeClient:
    def __init__(self, config, answer):
        self.config, self.answer, self.bodies = config, answer, []

    def observe(self, *args, **kwargs):
        pass

    def request(self, path, body, timeout=None):
        self.bodies.append(json.loads(json.dumps(body)))
        return {'choices': [{'message': {'content': json.dumps(self.answer)}}]}


VERDICT = {'decision': 'repair', 'question': '',
           'findings': [{'severity': 'major', 'path': 'a.py', 'line': 2, 'evidence': 'off by one', 'repair': 'use <='}]}
FILES = {'a.py': 'x = 1\ny = 2\n', 'b.py': 'z = 3\n'}


class ConstrainedVerdict(unittest.TestCase):
    def test_schema_names_exactly_the_files_and_the_verdict_keys(self):
        schema = review_schema(FILES)
        finding = schema['properties']['findings']['items']
        self.assertEqual(finding['properties']['path']['enum'], ['a.py', 'b.py'])
        self.assertEqual(set(schema['required']), {'decision', 'findings', 'question'})
        self.assertFalse(schema['additionalProperties'])

    def test_constrained_config_sends_json_schema(self):
        client = FakeClient({'model': 'm', 'constrained': True}, VERDICT)
        result = complete(client, 'sys', '{}', 'qa', schema=review_schema(FILES))
        sent = client.bodies[0]['response_format']
        self.assertEqual(sent['type'], 'json_schema')
        self.assertEqual(sent['json_schema']['schema']['properties']['findings']['items']['properties']['path']['enum'], ['a.py', 'b.py'])
        self.assertEqual(validate(result, FILES), VERDICT)

    def test_default_stays_json_object(self):
        for config in ({'model': 'm'}, {'model': 'm', 'constrained': False}):
            client = FakeClient(config, VERDICT)
            complete(client, 'sys', '{}', 'qa', schema=review_schema(FILES))
            self.assertEqual(client.bodies[0]['response_format'], {'type': 'json_object'})


class Sampling(unittest.TestCase):
    def test_recommended_values_replace_greedy_and_ignore_notes(self):
        body = {'model': 'm', 'temperature': 0, 'max_tokens': 10}
        sent = with_sampling(body, {'temperature': 1.0, 'top_p': 0.95, 'top_k': 20, 'source': 'gguf', 'seed': 3})
        self.assertEqual(sent, {'model': 'm', 'temperature': 1.0, 'top_p': 0.95, 'top_k': 20, 'min_p': 0, 'max_tokens': 10, 'seed': 3})
        self.assertEqual(with_sampling({}, {'temperature': 1.0})['top_k'], 0)  # unstated filters are off, not llama.cpp's defaults
        self.assertEqual(body['temperature'], 0)  # the caller's body is not changed

    def test_cell_config_takes_registry_sampling_only_when_asked(self):
        import rolebench
        registry = json.loads((ROOT / 'ops' / 'models' / 'registry.json').read_text())
        plain = rolebench.cell_config({'endpoint': 'http://127.0.0.1:1'}, registry, 'qwen4-35b', 'qa', 'none')
        self.assertNotIn('sampling', plain)
        tuned = rolebench.cell_config({'endpoint': 'http://127.0.0.1:1', 'sampling': 'recommended', 'seed': 2},
                                      registry, 'qwen4-35b', 'qa', 'none')
        self.assertEqual((tuned['sampling']['temperature'], tuned['sampling']['top_k'], tuned['sampling']['seed']), (1.0, 20, 2))

    def test_every_registry_model_has_sampling_with_a_source(self):
        registry = json.loads((ROOT / 'ops' / 'models' / 'registry.json').read_text())
        for name, model in registry['models'].items():
            self.assertIn('temperature', model.get('sampling', {}), name)
            self.assertTrue(model['sampling'].get('source'), name)


def write_cell(out, role, model, rows):
    cell = Path(out) / role / model / 'none'
    cell.mkdir(parents=True, exist_ok=True)
    with open(cell / 'results.jsonl', 'a') as f:
        for row in rows:
            f.write(json.dumps(row) + '\n')


class Standings(unittest.TestCase):
    def researcher_rows(self, right, n=40):
        return [{'id': f'i{k}', 'scored': True, 'correct': k < right} for k in range(n)]

    def test_clearly_worse_model_does_not_advance_and_close_one_does(self):
        with tempfile.TemporaryDirectory() as out:
            write_cell(out, 'researcher', 'a', self.researcher_rows(36))
            write_cell(out, 'researcher', 'b', self.researcher_rows(35))
            write_cell(out, 'researcher', 'c', self.researcher_rows(15))
            result = standings.standings('researcher', [out], keep=3, draws=500)
        self.assertEqual([r['model'] for r in result['models']], ['a', 'b', 'c'])
        self.assertEqual(result['advance'], ['a', 'b'])
        low, high = result['models'][0]['interval']
        self.assertTrue(low <= 0.9 <= high)

    def test_incomplete_model_is_flagged_for_rerun_not_compared(self):
        with tempfile.TemporaryDirectory() as out:
            write_cell(out, 'researcher', 'a', self.researcher_rows(30))
            rows = self.researcher_rows(30)
            for row in rows[:10]:
                row['scored'] = False
            write_cell(out, 'researcher', 'b', rows)
            result = standings.standings('researcher', [out], draws=200)
        self.assertEqual(result['items'], 40)
        self.assertEqual(result['rerun'], {'b': {'items': 30, 'of': 40}})

    def test_repeats_average_per_item(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            write_cell(one, 'coder', 'a', [{'commit': 'x', 'scored': True, 'hidden_pass': True},
                                           {'commit': 'y', 'scored': True, 'hidden_pass': False}])
            write_cell(two, 'coder', 'a', [{'commit': 'x', 'scored': True, 'hidden_pass': True},
                                           {'commit': 'y', 'scored': True, 'hidden_pass': True}])
            result = standings.standings('coder', [one, two], draws=100)
        self.assertEqual((result['models'][0]['score'], result['models'][0]['repeats']), (0.75, 2))

    def test_qa_malformed_counts_as_wrong_and_scores_are_balanced(self):
        rows = ([{'id': f'c{k}', 'label': 'correct', 'decision': 'pass'} for k in range(4)] +
                [{'id': f'd{k}', 'label': 'defective', 'decision': 'repair'} for k in range(2)] +
                [{'id': f'd{k}', 'label': 'defective', 'decision': None, 'malformed': True} for k in range(2, 4)])
        with tempfile.TemporaryDirectory() as out:
            write_cell(out, 'qa', 'a', rows)
            result = standings.standings('qa', [out], draws=100)
        self.assertEqual(result['models'][0]['score'], 0.75)  # (4/4 + 2/4) / 2

    def test_orchestrator_scores_file_f2_and_no_plan_zero(self):
        self.assertAlmostEqual(standings.item_score('orchestrator', {'file_recall': 1.0, 'file_precision': 0.5}), 5 / 6)  # F2
        self.assertAlmostEqual(standings.item_score('orchestrator', {'file_recall': 0.5, 'file_precision': 1.0}), 5 / 9)
        self.assertEqual(standings.item_score('orchestrator', {'file_recall': 1.0, 'file_precision': 1.0, 'no_plan': True}), 0.0)


if __name__ == '__main__':
    unittest.main()


class StandingsReviewFixes(unittest.TestCase):
    """Defects found by the unit 25 review of 4ea7412."""

    def rows(self, right, n=20):
        return [{'id': f'i{k}', 'scored': True, 'correct': k < right} for k in range(n)]

    def nested(self, out, model, rows, arm='none'):  # the screen's layout: OUT/ROLE/MODEL/ROLE/MODEL/ARM
        cell = Path(out) / 'researcher' / model / 'researcher' / model / arm
        cell.mkdir(parents=True, exist_ok=True)
        (cell / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        return Path(out) / 'researcher' / model

    def test_ties_are_cut_the_same_way_every_time(self):
        with tempfile.TemporaryDirectory() as out:
            for m in ('b', 'a', 'c'):
                self.nested(out, m, self.rows(15))
            results = {tuple(standings.standings('researcher', [out], keep=2, draws=50)['advance']) for _ in range(3)}
        self.assertEqual(results, {('a', 'b')})

    def test_cpu_fallback_cells_are_not_scored(self):
        with tempfile.TemporaryDirectory() as out:
            self.nested(out, 'a', self.rows(15))
            (self.nested(out, 'b', self.rows(20)) / 'INVALID_CPU').touch()
            result = standings.standings('researcher', [out], draws=50)
        self.assertEqual([r['model'] for r in result['models']], ['a'])

    def test_skill_arms_are_entries_not_repeats(self):
        with tempfile.TemporaryDirectory() as out:
            self.nested(out, 'a', self.rows(10))
            self.nested(out, 'a', self.rows(20), arm='sflo')
            result = standings.standings('researcher', [out], draws=50)
        self.assertEqual({r['model']: r['repeats'] for r in result['models']}, {'a': 1, 'a+sflo': 1})

    def test_no_complete_model_does_not_crash(self):
        with tempfile.TemporaryDirectory() as out:
            self.nested(out, 'a', [{'id': f'x{k}', 'scored': True, 'correct': True} for k in range(5)])
            self.nested(out, 'b', [{'id': f'y{k}', 'scored': True, 'correct': True} for k in range(5)])
            result = standings.standings('researcher', [out], draws=10)
        self.assertEqual((result['advance'], sorted(result['rerun'])), ([], ['a', 'b']))


class PublicSuites(unittest.TestCase):
    def test_harbor_rows_score_agent_timeouts_and_skip_harness_errors(self):
        import harbor_rows
        with tempfile.TemporaryDirectory() as job, tempfile.TemporaryDirectory() as out:
            results = {'a': {'task_name': 'org/a', 'verifier_result': {'rewards': {'reward': 1.0}}, 'exception_info': None},
                       'b': {'task_name': 'org/b', 'verifier_result': None,
                             'exception_info': {'exception_type': 'AgentTimeoutError'}},
                       'c': {'task_name': 'org/c', 'verifier_result': None,
                             'exception_info': {'exception_type': 'EnvironmentBuildError'}}}
            for name, result in results.items():
                (Path(job) / name).mkdir()
                (Path(job) / name / 'result.json').write_text(json.dumps(result))
            harbor_rows.convert(job, out, 'suite', 'm1')
            rows = {r['id']: r for r in map(json.loads, (Path(out) / 'suite/m1/none/results.jsonl').read_text().splitlines())}
            result = standings.standings('suite', [out], draws=20)
        self.assertEqual((rows['org/a']['reward'], rows['org/b']['reward'], rows['org/c']['scored']), (1.0, 0.0, False))
        self.assertEqual(result['models'][0]['score'], 0.5)  # a and b scored, c asked again later

    def test_pick_is_fixed_filtered_and_a_prefix_of_larger_picks(self):
        import harbor_pick
        with tempfile.TemporaryDirectory() as d:
            for k in range(12):
                (Path(d) / f't{k}').mkdir()
                category = 'feature' if k % 2 else 'bugfix'
                (Path(d) / f't{k}' / 'task.toml').write_text(f'[task]\nname = "org/t{k}"\n[metadata]\ncategory = "{category}"\n')
            small, large = harbor_pick.pick(d, 3, categories={'feature'}), harbor_pick.pick(d, 5, categories={'feature'})
            self.assertEqual(large[:3], small)
            self.assertTrue(all(int(n.split('t')[-1]) % 2 for n in large))
            self.assertEqual(harbor_pick.pick(d, 3, skip=2), harbor_pick.pick(d, 5)[2:5])
