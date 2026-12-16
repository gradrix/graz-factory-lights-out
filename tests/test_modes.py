"""Role slots and factory mode (unit 26a, ops/factory/modes.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'factory'))
import modes  # noqa: E402

REGISTRY = {'models': {'qwen4-35b': {'reasoning': 'high'}, 'flash-next-coder': {'reasoning': 'low'}, 'plain': {}}}


class Resolve(unittest.TestCase):
    def test_an_old_config_fills_every_role_with_its_model_and_qa_with_its_reviewer(self):
        slots = modes.resolve({'model': 'qwen4-35b', 'review_model': 'flash-next-coder'}, REGISTRY)
        self.assertEqual({r: (s.kind, s.model, s.reasoning) for r, s in slots.items()}, {
            'intent': ('local', 'qwen4-35b', 'high'), 'planner': ('local', 'qwen4-35b', 'high'),
            'coder': ('local', 'qwen4-35b', 'high'), 'researcher': ('local', 'qwen4-35b', 'high'),
            'test_reviewer': ('local', 'qwen4-35b', 'high'),
            'test_designer': ('local', 'qwen4-35b', 'high'),
            'qa': ('local', 'flash-next-coder', 'low')})

    def test_old_config_worker_configs_match_the_benchmark_cell(self):
        base = {'endpoint': 'e', 'model': 'qwen4-35b', 'review_model': 'flash-next-coder', 'reasoning': 'medium'}
        self.assertEqual(modes.role_config(base, REGISTRY, 'coder'), {
            'endpoint': 'e', 'model': 'qwen4-35b', 'reasoning': 'high',
            'review_model': 'flash-next-coder', 'review_reasoning': 'low'})
        self.assertEqual(modes.role_config({'endpoint': 'e', 'model': 'qwen4-35b'}, REGISTRY, 'coder'),
                         {'endpoint': 'e', 'model': 'qwen4-35b', 'reasoning': 'high',  # self-review at its own level,
                          'review_model': 'qwen4-35b', 'review_reasoning': 'high'})  # as job 146's self arm sets it

    def test_roles_override_the_defaults_and_unregistered_levels_fall_back_to_the_base(self):
        slots = modes.resolve({'model': 'qwen4-35b', 'reasoning': 'low', 'roles': {'researcher': 'plain'}}, REGISTRY)
        self.assertEqual((slots['researcher'].model, slots['researcher'].reasoning), ('plain', 'low'))
        self.assertEqual(slots['coder'].model, 'qwen4-35b')

    def test_a_factory_config_sets_a_role_s_reasoning_and_the_publisher_s_sampling(self):
        # owner 2026-12-14: the coder at the model's highest effort with its recommended sampling, not greedy decoding;
        # the benchmarks keep the registry's level and their own sampling
        registry = {'models': {'qwen4-35b': {'reasoning': 'high', 'sampling': {
            'temperature': 1, 'top_p': 0.95, 'top_k': 20, 'source': 'gguf'}}}}
        config = {'mode': 'hybrid', 'model': 'qwen4-35b', 'sampling': 'recommended', 'role_reasoning': {'coder': 'xhigh'},
                  'roles': {'planner': 'codex:gpt-6.1-sol'}}
        coder = modes.role_config(config, registry, 'coder')
        self.assertEqual((coder['reasoning'], coder['sampling']), ('xhigh', {'temperature': 1, 'top_p': 0.95, 'top_k': 20}))
        self.assertNotIn('role_reasoning', coder)
        self.assertEqual(modes.role_config(config, registry, 'researcher')['reasoning'], 'high')
        self.assertNotIn('sampling', modes.role_config(config, registry, 'planner'))  # hosted: no local sampling
        self.assertNotIn('sampling', modes.role_config({'model': 'qwen4-35b'}, registry, 'coder'))

    def test_hybrid_mode_takes_a_hosted_master(self):
        slots = modes.resolve({'mode': 'hybrid', 'model': 'qwen4-35b',
                               'roles': {'planner': 'codex:gpt-6.1-sol', 'intent': 'codex:gpt-6.1-sol'}}, REGISTRY)
        self.assertEqual((slots['planner'].kind, slots['planner'].model), ('hosted', 'gpt-6.1-sol'))
        self.assertEqual(slots['coder'].kind, 'local')
        hosted = modes.role_config({'mode': 'hybrid', 'model': 'qwen4-35b',
                                    'roles': {'planner': 'codex:gpt-6.1-sol', 'qa': 'codex:gpt-6.1-sol'}},
                                   REGISTRY, 'planner')
        self.assertEqual(hosted['model'], 'codex:gpt-6.1-sol')
        coder = modes.role_config({'mode':'frontier-only', 'model':'codex:frontier'}, REGISTRY, 'coder')
        self.assertEqual((coder['worker'], coder['review_model']), ('codex', 'codex:frontier'))
        with self.assertRaisesRegex(modes.ModeError, 'requires hosted'):
            modes.resolve({'mode':'frontier-only', 'model':'qwen4-35b'}, REGISTRY)

    def test_role_skills_do_not_leak_between_coding_and_review(self):
        config = {'model': 'qwen4-35b', 'role_skills': {'coder': '/skills/code.md', 'qa': '/skills/check.md'}}
        self.assertEqual(modes.role_config(config, REGISTRY, 'coder')['skill_file'], '/skills/code.md')
        self.assertEqual(modes.role_config(config, REGISTRY, 'coder')['review_skill_file'], '/skills/check.md')
        self.assertEqual(modes.role_config(config, REGISTRY, 'qa')['skill_file'], '/skills/check.md')
        self.assertNotIn('skill_file', modes.role_config(config, REGISTRY, 'planner'))

    def test_refusals(self):
        cases = [
            ({'model': 'qwen4-35b', 'roles': {'planner': 'codex:gpt-6.1-sol'}}, 'allowed only in hybrid'),
            ({'mode': 'hybrid', 'model': 'qwen4-35b', 'roles': {'planner': 'codex:'}}, 'needs a model'),
            ({'mode': 'cloud', 'model': 'qwen4-35b'}, 'unknown mode'),
            ({'model': 'qwen4-35b', 'roles': {'designer': 'plain'}}, 'unknown role'),
            ({'model': 'nope'}, "unknown model 'nope'"),
            ({'roles': {'coder': 'plain'}}, 'role intent has no model'),
        ]
        for config, message in cases:
            with self.subTest(message), self.assertRaisesRegex(modes.ModeError, message):
                modes.resolve(config, REGISTRY)

    def test_the_real_registry_resolves_the_factory_default(self):
        import json
        registry = json.loads((Path(__file__).resolve().parents[1] / 'ops' / 'models' / 'registry.json').read_text())
        self.assertEqual(modes.resolve({'model': 'qwen4-35b', 'reasoning': 'medium'}, registry)['researcher'].reasoning, 'high')


if __name__ == '__main__':
    unittest.main()
