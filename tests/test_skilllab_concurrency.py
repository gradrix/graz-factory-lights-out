import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'skilllab'))
import concurrency  # noqa: E402


def samples(out, values):
    (Path(out) / 'load.jsonl').write_text(''.join(
        json.dumps({'ts': i, 'processing': p, 'deferred': d}) + '\n' for i, (p, d) in enumerate(values)))


class Decide(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()

    def test_a_gpu_often_idle_gets_one_more_trial_up_to_the_cap(self):
        self.assertEqual(concurrency.current(self.out, 3), 2)
        samples(self.out, [(0, 0)] * 6 + [(1, 0)] * 14)  # idle 30%
        self.assertEqual(concurrency.decide(self.out, 3)[0], 3)
        samples(self.out, [(0, 0)] * 10 + [(1, 0)] * 10)
        self.assertEqual(concurrency.decide(self.out, 3)[0], 3)  # the cap: k and SKILLS_MAX_PARALLEL
        self.assertEqual(concurrency.current(self.out, 3), 3)
        self.assertEqual(concurrency.current(self.out, 2), 2)  # a cell with k=2 never runs 3

    def test_requests_waiting_for_a_slot_or_a_saturated_gpu_get_one_fewer(self):
        samples(self.out, [(4, 1)] * 3 + [(3, 0)] * 17)  # waiting for a slot in 15% of samples
        self.assertEqual(concurrency.decide(self.out, 3)[0], 1)
        concurrency.save(self.out, {'n': 3, 'history': []})
        samples(self.out, [(3, 0)] * 20)  # never idle, 3 generating: vLLM still scales there (default BUSY_DOWN 6)
        self.assertEqual(concurrency.decide(self.out, 3)[0], 3)
        with mock.patch.object(concurrency, 'BUSY_DOWN', 2.5):  # llama.cpp saturated near 2.5 streams
            self.assertEqual(concurrency.decide(self.out, 3)[0], 2)

    def test_a_busy_but_not_saturated_gpu_or_too_few_samples_keep_the_count(self):
        samples(self.out, [(0, 0)] * 2 + [(2, 0)] * 18)  # idle 10%, 1.8 generating
        self.assertEqual(concurrency.decide(self.out, 3)[0], 2)
        samples(self.out, [(0, 0)] * 5)
        n, reading = concurrency.decide(self.out, 3)
        self.assertEqual((n, reading['samples']), (2, 5))
        self.assertEqual(len(concurrency.state(self.out)['history']), 2)

    def test_the_max_parallel_setting_caps_the_count(self):
        with mock.patch.dict(os.environ, {'SKILLS_MAX_PARALLEL': '1'}):
            self.assertEqual(concurrency.current(self.out, 3), 1)


class Watch(unittest.TestCase):
    def test_samples_are_written_and_an_unloaded_model_is_skipped(self):
        out = tempfile.mkdtemp()
        reads = iter([(2.0, 0.0), None, (1.0, 1.0)])
        left = [3]

        def stop():
            left[0] -= 1
            return left[0] < 0
        with mock.patch.object(concurrency, 'EVERY_S', 0):
            concurrency.watch(out, 'm', read=lambda m: next(reads), stop=stop)
        lines = [json.loads(x) for x in (Path(out) / 'load.jsonl').read_text().splitlines()]
        self.assertEqual([(x['processing'], x['deferred']) for x in lines], [(2.0, 0.0), (1.0, 1.0)])


if __name__ == '__main__':
    unittest.main()


class ParseLoad(unittest.TestCase):
    def test_llama_cpp_and_vllm_metrics_both_give_generating_and_waiting(self):
        llama = 'llamacpp:requests_processing 2\nllamacpp:requests_deferred 1\n'
        vllm = ('# HELP x\nvllm:num_requests_running{engine="0",model_name="qwen4-35b-nvfp4"} 3.0\n'
                'vllm:num_requests_waiting{engine="0",model_name="qwen4-35b-nvfp4"} 2.0\n'
                'vllm:num_requests_waiting_by_reason{engine="0",reason="capacity"} 2.0\n')
        self.assertEqual(concurrency.parse_load(llama), (2.0, 1.0))
        self.assertEqual(concurrency.parse_load(vllm), (3.0, 2.0))
        self.assertIsNone(concurrency.parse_load('other 1\n'))
