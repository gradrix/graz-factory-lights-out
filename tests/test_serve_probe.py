"""The tier B speed gate and the malformed-verdict probe (ops/benchmark/serve_probe.py), shown failing on bad input."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'benchmark'))

import serve_probe  # noqa: E402


def timings(read, write):
    return {'timings': {'prompt_n': 30000, 'prompt_per_second': read, 'predicted_per_second': write}}


class Speed(unittest.TestCase):
    def run_gate(self, answers):
        def ask(body):
            answer = answers[body['model']]
            if isinstance(answer, Exception):
                raise answer
            return answer
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / 'ok.txt'
            kept = serve_probe.speed(out, list(answers), ask=ask)
            self.assertEqual(out.read_text().split(), kept)
        return kept

    def test_the_spilled_model_of_2026_12_10_is_left_out(self):
        self.assertEqual(self.run_gate({'spilled': timings(82.5, 9.6), 'offloaded': timings(900, 40)}), ['offloaded'])

    def test_errors_and_missing_timings_are_not_usable(self):
        self.assertEqual(self.run_gate({'down': OSError('refused'), 'mute': {}, 'half': timings(900, None)}), [])

    def test_fastest_first_within_the_budget(self):
        kept, out = serve_probe.choose({'b': 300.0, 'a': 100.0, 'c': 440.0, 'd': None})
        self.assertEqual(kept, ['a', 'b'])  # 100 + 300 s x 70 = 7.8 h; c would add 8.6 h
        self.assertIn('budget', out['c'])
        self.assertEqual(out['d'], 'not measured')

    def test_no_usable_model_writes_an_empty_list(self):
        self.assertEqual(self.run_gate({'down': OSError('refused')}), [])


class Verdicts(unittest.TestCase):
    def answer(self, content, finish='stop', thought=''):
        return {'choices': [{'finish_reason': finish, 'message': {'content': content, 'reasoning_content': thought}}],
                'usage': {'completion_tokens': 5}}

    def test_truncated_thought_and_bad_json_are_told_apart(self):
        cut = serve_probe.sizes(self.answer('', 'length', 'hmm'))
        self.assertEqual((cut['finish'], cut['answer_chars'], cut['thought_chars'], cut['json']), ('length', 0, 3, False))
        self.assertEqual(serve_probe.sizes(self.answer('{"a": 1'))['json'], False)
        self.assertEqual(serve_probe.sizes(self.answer('{"a": 1}'))['json'], True)

    def test_each_arm_changes_only_its_setting_and_rows_hold_no_item_text(self):
        items = [(f't/{label}-{k}', {'objective': 'SECRET', 'patch': 'p', 'files': {'a.py': 'x\n'}, 'label': label})
                 for label in ('correct', 'defective') for k in range(9)]
        bodies = []

        def ask(body, timeout=None):
            bodies.append(body)
            return self.answer('{"why": "SECRET"}')
        with tempfile.TemporaryDirectory() as root, mock.patch.object(serve_probe, 'ask', ask), \
                mock.patch('qa_items.load', return_value=items):
            out = Path(root) / 'rows.jsonl'
            self.assertEqual(serve_probe.verdicts('items', out, ['m'], count=4), 0)
            rows = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertNotIn('SECRET', out.read_text())
        self.assertEqual([sum(r['label'] == label for r in rows if r['arm'] == 'as-is') for label in ('correct', 'defective')], [2, 2])
        base, schema, low, room = bodies[0], bodies[4], bodies[8], bodies[12]
        self.assertEqual((base['max_tokens'], base['reasoning_effort'], base['response_format']['type']), (4096, 'medium', 'json_object'))
        self.assertEqual({**schema, 'response_format': base['response_format']}, base)
        self.assertEqual(schema['response_format']['type'], 'json_schema')
        self.assertEqual({**low, 'reasoning_effort': 'medium'}, base)
        self.assertEqual({**room, 'max_tokens': 4096}, base)

    def test_request_errors_are_counted(self):
        items = [('t/a', {'objective': '', 'patch': '', 'files': {}, 'label': 'correct'})]
        with tempfile.TemporaryDirectory() as root, mock.patch.object(serve_probe, 'ask', side_effect=OSError('down')), \
                mock.patch('qa_items.load', return_value=items):
            self.assertEqual(serve_probe.verdicts('items', Path(root) / 'r', ['m'], count=2), len(serve_probe.ARMS))


if __name__ == '__main__':
    unittest.main()
