import json
from pathlib import Path
import tempfile
import unittest

from gflo.worker import SYSTEM, ModelWorker, skill_prompt
from test_navigation import CONFIG, Sandbox

REPO = Path(__file__).resolve().parents[1]


class SkillPromptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.skill = Path(directory.name) / 'demo'
        (self.skill / 'references').mkdir(parents=True)
        (self.skill / 'SKILL.md').write_text('---\nname: demo\n---\nAlways write the test first.\n')
        (self.skill / 'references' / 'b.md').write_text('Reference B.\n')
        (self.skill / 'references' / 'a.md').write_text('Reference A.\n')
        (self.skill / 'notes.txt').write_text('not markdown\n')

    def test_no_skill_configured_gives_no_text(self):
        self.assertEqual(skill_prompt({}), '')

    def test_skill_body_comes_first_then_its_markdown_references_in_path_order(self):
        text = skill_prompt({'skill_file': str(self.skill)})
        body, a, b = text.index('Always write the test first.'), text.index('Reference A.'), text.index('Reference B.')
        self.assertLess(body, a)
        self.assertLess(a, b)
        self.assertIn('references/a.md', text)
        self.assertNotIn('not markdown', text)

    def test_adapter_note_is_on_by_default_and_can_be_switched_off_for_the_pilot(self):
        with_note = skill_prompt({'skill_file': str(self.skill)})
        without = skill_prompt({'skill_file': str(self.skill), 'skill_adapter': False})
        self.assertIn('no subagents', with_note)
        self.assertNotIn('no subagents', without)
        self.assertIn('Always write the test first.', without)

    def test_links_to_files_not_given_to_the_model_are_listed_as_unavailable(self):
        (self.skill / "SKILL.md").write_text("Use [a](references/a.md), [qa](../s-qa/SKILL.md) and [web](https://x.org/y.md).\n")
        text = skill_prompt({"skill_file": str(self.skill)})
        self.assertIn("not available in this run: ../s-qa/SKILL.md", text)
        self.assertNotIn("references/a.md,", text.split("not available")[1])
        self.assertNotIn("x.org", text.split("not available")[1])
        (self.skill / "SKILL.md").write_text("Use [a](references/a.md).\n")
        self.assertNotIn("not available", skill_prompt({"skill_file": str(self.skill)}))

    def test_a_single_file_skill_is_accepted(self):
        self.assertIn('Always write the test first.', skill_prompt({'skill_file': str(self.skill / 'SKILL.md')}))

    def test_a_missing_skill_is_a_configuration_error_not_a_silent_empty_arm(self):
        with self.assertRaises(ValueError):
            skill_prompt({'skill_file': str(self.skill / 'absent')})

    def test_every_pinned_arm_skill_loads(self):
        arms = json.loads((REPO / 'ops/skills/arms.json').read_text())['arms']
        for arm, roles in arms.items():
            for role, skill in roles.items():
                with self.subTest(arm=arm, role=role):
                    self.assertGreater(len(skill_prompt({'skill_file': str(REPO / 'ops/skills' / skill)})), 500)


class SkillWorkerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name) / 'workspace'
        self.workspace.mkdir()
        self.skill = Path(directory.name) / 'SKILL.md'
        self.skill.write_text('Always write the test first.\n')
        self.task = {'objective': 'Fix', 'max_turns': 5, 'checks': [], 'environment': {'profile': 'python-project', 'image': 'i', 'runtime': 'r'}}

    def first_system_prompt(self, config):
        worker = ModelWorker(dict(CONFIG, **config), Sandbox())
        bodies = []
        def request(path, body, **kwargs):
            bodies.append(json.loads(json.dumps(body)))
            return {'choices': [{'message': {'role': 'assistant', 'content': 'Done'}}]}
        worker.request = request
        worker(self.workspace, self.task, None, 1)
        return bodies[0]['messages'][0]['content']

    def test_worker_system_prompt_is_unchanged_without_a_skill(self):
        self.assertEqual(self.first_system_prompt({}), SYSTEM)

    def test_worker_system_prompt_carries_the_configured_skill_after_the_contract(self):
        prompt = self.first_system_prompt({'skill_file': str(self.skill)})
        self.assertTrue(prompt.startswith(SYSTEM))
        self.assertIn('Always write the test first.', prompt)


if __name__ == '__main__':
    unittest.main()
