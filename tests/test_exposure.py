"""Synthetic Pi logs only. No raw content should escape the audit."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'skilllab'))
import evidence
import lab


class Exposure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'skills-lab'
        self.skill = root / 'code/ops/skills/example'
        self.skill.mkdir(parents=True)
        self.body = 'private text\n'
        (self.skill / 'SKILL.md').write_text(self.body)
        (self.skill / 'note.md').write_text(self.body)
        self.cell = root / 'runs/check'
        self.job = self.cell / 'jobs/task/job'
        self.agent = self.job / 'trial/agent'
        self.agent.mkdir(parents=True)
        (self.agent.parent / 'result.json').write_text('{"trial_name":"trial"}')
        (self.cell / 'cell.json').write_text(json.dumps(dict(arm='demo', skills='skills-lab/code/ops/skills/example')))
        (self.cell / 'inputs.json').write_text(json.dumps(dict(arm='demo', revision=evidence.digest([evidence.tree(self.skill)]))))
        self.path = '/root/.agents/skills/example/SKILL.md'

    def events(self, text=None, path=None, tool='read'):
        args = dict(path=path or self.path) if tool == 'read' else dict(command='cat ' + self.path)
        call = dict(toolName=tool, toolCallId='id')
        result = dict(content=[dict(type='text', text=text or self.body)])
        return [dict(type='tool_execution_start', args=args, **call),
                dict(type='tool_execution_end', result=result, isError=False, **call),
                dict(type='message_end', message=dict(role='toolResult', isError=False, **call, **result)),
                dict(type='message_end', message=dict(role='assistant', stopReason='stop', content=[dict(type='text', text='ok')]))]

    def row(self, events):
        (self.agent / 'pi.txt').write_text(''.join(json.dumps(e) + '\n' for e in events))
        row, = lab.rows(self.job, 'demo')
        self.assertNotIn('private text', json.dumps(row))
        self.assertNotIn(self.path, json.dumps(row))
        return row

    def test_standalone_row_uses_same_frozen_revision(self):
        self.row(self.events())
        self.assertIs(lab.row_of(self.agent.parent, 'demo')['skill_read_verified'], True)

    def test_exact_delivery_is_independent_of_trajectory_proxy(self):
        for tool in ('read', 'bash'):
            row = self.row(self.events(tool=tool))
            self.assertFalse(row['skill_opened'])
            self.assertIs(row['skill_read_verified'], True)

    def test_only_ordered_matching_success_with_followup_counts(self):
        failed = self.events()
        failed[1]['isError'] = True
        mismatch = self.events()
        mismatch[2]['message']['content'] = []
        events = self.events()
        for log, state in [(failed, 'error'), (mismatch, 'unknown'), (self.events('partial'), 'partial_or_different'),
                           (events[:-1], 'no_following_turn'), (events * 2, 'unknown'),
                           ([events[0], events[2], events[1], events[3]], 'unknown')]:
            row = self.row(log)
            self.assertIsNot(row['skill_read_verified'], True)
            self.assertGreater(row['skill_read_audit']['entry'][state], 0)
        dep = self.row(self.events(path=self.path.replace('SKILL', 'note')))
        self.assertIs(dep['skill_read_verified'], False)
        self.assertEqual(dep['skill_read_audit']['dependency'], {'exact': 1})

    def test_invalid_unicode_cannot_establish_delivery(self):
        self.assertIsNone(self.row(self.events(chr(0xd800)))['skill_read_verified'])

    def test_missing_log_and_changed_revision_are_unknown(self):
        self.assertIsNone(self.row([])['skill_read_verified'])
        (self.skill / 'note.md').write_text('drift')
        self.assertIsNone(self.row(self.events())['skill_read_verified'])

    def test_legacy_rows_are_unknown_even_with_positive_proxy(self):
        legacy = dict(arm='demo', task='test', skill_opened=True)
        report = lab.compare([legacy, dict(legacy, skill_read_verified=True)], 'demo')
        self.assertEqual(report['skill_opened_share'], 1)
        self.assertEqual(report['skill_read_unknown'], 1)
        self.assertIsNone(report['skill_read_verified_share'])

    def test_followup_requires_a_real_model_response(self):
        for reason, content in [('stop', []), ('stop', [dict(type='text', text=' ')]),
                                ('error', []), ('aborted', [dict(type='text', text='partial')])]:
            events = self.events()
            events[-1]['message'].update(stopReason=reason, content=content)
            self.assertIsNot(self.row(events)['skill_read_verified'], True)
        events = self.events()
        events[-1]['message'].update(stopReason='toolUse', content=[dict(type='toolCall', name='read')])
        self.assertIs(self.row(events)['skill_read_verified'], True)

    def test_package_import_and_registered_bundle(self):
        import shutil
        from ops.skilllab import components, lab as package_lab
        arm = 'sflo-open'
        paths = components.registry()[arm]
        ops = Path(lab.__file__).resolve().parents[1]
        dirs = [self.skill.parents[1] / path for path in paths]
        for src, dst in zip(paths, dirs):
            shutil.copytree(ops / src, dst)
        skills = ' '.join('skills-lab/code/ops/' + path for path in paths)
        (self.cell / 'cell.json').write_text(json.dumps(dict(arm=arm, skills=skills)))
        revision = evidence.digest([evidence.tree(d) for d in dirs])
        (self.cell / 'inputs.json').write_text(json.dumps(dict(arm=arm, revision=revision)))
        self.row(self.events((dirs[1] / 'SKILL.md').read_text(), f'/root/.agents/skills/{dirs[1].name}/SKILL.md'))
        row, = package_lab.rows(self.job, arm)
        self.assertIs(row['skill_read_verified'], True)

    def test_cpu_worker_can_import_standalone_comparison_copy(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('gflo._bench', lab.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.compare([], 'demo')['skill_read_total'], 0)
