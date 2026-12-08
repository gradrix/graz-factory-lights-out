import json
import tempfile
import unittest
from pathlib import Path

from ops.benchmark import skillsearch as ss


def make_items(tasks=10):
    items = []
    for t in range(tasks):
        items.append((f't{t}/ref', {'label': 'correct', 'objective': 'o', 'patch': 'p'}))
        items.append((f't{t}/mut-1', {'label': 'defective', 'objective': 'o', 'patch': 'p', 'mutation': {'path': 'a.py', 'line': 3}}))
        items.append((f't{t}/mut-2', {'label': 'defective', 'objective': 'o', 'patch': 'p', 'mutation': {'path': 'a.py', 'line': 5}}))
    return items


def reviewer(behaviour):
    """BEHAVIOUR(text, item_id, item) -> decision; returns a review function like rolebench.qa_row."""
    def review(text, item_id, item):
        return {'id': item_id, 'label': item['label'], 'scored': True, 'malformed': False,
                'decision': behaviour(text, item_id, item)}
    return review


class SplitTests(unittest.TestCase):
    def test_split_is_stable_and_keeps_each_task_on_one_side(self):
        items = make_items(30)
        search, held = ss.split(items)
        self.assertEqual((search, held), ss.split(items))
        self.assertFalse({ss.task_of(i) for i in search} & {ss.task_of(i) for i in held})
        self.assertTrue(len(search) > len(held) > 0)

    def test_weights_make_the_mean_balanced_accuracy(self):
        items = make_items(4)
        ids = {i for i, _ in items}
        w = ss.weights(items, ids)
        # accept every correct patch, catch no defect: balanced accuracy 0.5
        rows = {i: {'label': item['label'], 'scored': True, 'decision': 'pass'} for i, item in items}
        self.assertAlmostEqual(ss.score(rows, w), 0.5)


class GreedyTests(unittest.TestCase):
    def test_keeps_the_helpful_practice_and_leaves_the_harmful_and_useless_ones(self):
        items = make_items(20)
        ids = [i for i, _ in items]

        def behaviour(text, item_id, item):
            if item['label'] == 'correct':
                return 'repair' if 'NITPICK' in text else 'pass'
            return 'repair' if 'TRACE' in text else ('repair' if item_id.endswith('1') else 'pass')

        with tempfile.TemporaryDirectory() as out:
            reviews = ss.Reviews(out, items, reviewer(behaviour))
            w = ss.weights(items, set(ids))
            names, text = ss.greedy(reviews, ids, w, {'trace': 'TRACE inputs', 'nitpick': 'NITPICK style', 'noop': 'be nice'},
                                    log=lambda line: None)
            self.assertEqual(names, ['trace'])
            self.assertIn('TRACE inputs', text)
            cached = len(Path(out, 'cache.jsonl').read_text().splitlines())
            ss.greedy(reviews, ids, w, {'trace': 'TRACE inputs', 'nitpick': 'NITPICK style', 'noop': 'be nice'}, log=lambda line: None)
            self.assertEqual(cached, len(Path(out, 'cache.jsonl').read_text().splitlines()))  # second run: all cached

    def test_a_cache_survives_a_new_process(self):
        items = make_items(2)
        calls = []
        with tempfile.TemporaryDirectory() as out:
            first = ss.Reviews(out, items, reviewer(lambda *a: calls.append(1) or 'pass'))
            first.get('x', [i for i, _ in items])
            second = ss.Reviews(out, items, reviewer(lambda *a: calls.append(1) or 'pass'))
            second.get('x', [i for i, _ in items])
        self.assertEqual(len(calls), len(items))

    def test_unscored_rows_are_asked_again(self):
        items = make_items(1)
        answers = iter([{'scored': False, 'error': 'timeout'}] + [{}] * 10)

        def review(text, item_id, item):
            return dict({'id': item_id, 'label': item['label'], 'scored': True, 'malformed': False, 'decision': 'pass'}, **next(answers))
        with tempfile.TemporaryDirectory() as out:
            reviews = ss.Reviews(out, items, review)
            first = reviews.get('', [items[0][0]])
            again = reviews.get('', [items[0][0]])
        self.assertFalse(first[items[0][0]]['scored'])
        self.assertTrue(again[items[0][0]]['scored'])


class AdapterTests(unittest.TestCase):
    def test_reflection_records_say_what_the_right_verdict_was_and_where_the_defect_is(self):
        items = make_items(1)
        with tempfile.TemporaryDirectory() as out:
            reviews = ss.Reviews(out, items, reviewer(lambda *a: 'pass'))
            adapter = ss.Adapter(reviews, ss.weights(items, {i for i, _ in items}))
            try:
                batch = adapter.evaluate(items, {'practices': 'x'}, capture_traces=True)
            except ModuleNotFoundError:
                self.skipTest('gepa is installed only in the gflo-gepa image')
            records = adapter.make_reflective_dataset({'practices': 'x'}, batch, ['practices'])['practices']
        self.assertEqual(batch.scores[0] > 0, True)  # the correct patch was passed
        wrong = [r for r in records if r['Feedback'].startswith('Wrong')]
        self.assertEqual(len(wrong), 2)
        self.assertIn('a.py line 3', wrong[0]['Feedback'])

    def test_micro_skill_text_drops_its_source_comment(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'm.md'
            path.write_text('Do the thing.\n<!-- source: x -->\n')
            self.assertEqual(ss.micro(path), 'Do the thing.')
            self.assertEqual(ss.compose(['Do the thing.']), ss.HEADER + '- Do the thing.')
            self.assertEqual(ss.compose([]), '')


if __name__ == '__main__':
    unittest.main()
