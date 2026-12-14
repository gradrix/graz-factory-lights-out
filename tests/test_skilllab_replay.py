import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.skilllab import replay


class ReplayTest(unittest.TestCase):
    def test_pair_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('suite/task', 'old/demo', 'new/demo'):
                (root/name).mkdir(parents=True)
                (root/name/'SKILL.md').write_text(name)
            (root/'tasks').write_text('task\n')
            run = root/'run'
            replay.freeze(run, root/'suite', root/'tasks', root/'old', root/'new', 2)

            def cell(cmd, **kwargs):
                out = Path(cmd[cmd.index('--out')+1])
                out.mkdir()
                arm = cmd[cmd.index('--arm')+1]
                row = dict(task='lab/task', arm=arm, dims={'format': int(arm == 'before')},
                           score=int(arm == 'before'), skill_opened=True)
                (out/'rows.jsonl').write_text(''.join(json.dumps(dict(row, trial=str(i)))+'\n' for i in range(2)))

            with patch.object(replay.subprocess, 'run', side_effect=cell) as call:
                result = replay.run(run, 'qwen4-35b')
                self.assertEqual(call.call_count, 2)
                self.assertEqual(result['changes']['task']['format'], -1)
                (run/'suite/task/SKILL.md').write_text('changed')
                with self.assertRaises(ValueError):
                    replay.run(run, 'other')

    def test_routes(self):
        import os
        from ops.skilllab import view
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('suite/a', 'suite/b', 'old/demo', 'new/demo'):
                (root/name).mkdir(parents=True)
                (root/name/'SKILL.md').write_text(name)
            (root/'tasks').write_text('a\nb\n')
            run = root/'replays/edit'
            replay.freeze(run, root/'suite', root/'tasks', root/'old', root/'new', 1)
            for name, script in {
                'lease': 'echo "$*" >> "$HOME/leases"\nexec harbor -i "$TASK" -o "$out/jobs/$TASK"',
                'harbor': r"""
echo "$*" >> "$HOME/args"
while [ $# -gt 0 ]; do
  case "$1" in -o) job=$2 ;; -i) task=$2 ;; esac
  shift
done
mkdir -p "$job/t"
touch "$job/job.log"
echo '{"trial_name":"t","task_name":"'"$task"'","verifier_result":{"rewards":{"accuracy":1}}}' > "$job/t/result.json"
""",
            }.items():
                (root/name).write_text('#!/bin/bash\nset -eu\n'+script)
                (root/name).chmod(0o700)
            with patch.dict(os.environ, HOME=tmp, PATH=tmp+':'+os.environ['PATH'],
                            GPU_LEASE_BIN=str(root/'lease'), SKILLS_LAB=tmp,
                            SKILLS_GATEWAY='https://gateway.invalid', SKILLS_GATEWAY_TOKEN='fake'), \
                    patch.object(view, 'LAB', root):
                replay.run(run, 'qwen4-35b')
                replay.run(run, 'claude-test', True)
                self.assertEqual(len((root/'leases').read_text().splitlines()), 4)
                self.assertEqual((root/'args').read_text().count('anthropic-messages'), 4)
                self.assertEqual(view.page(view.data()).count('<h2>Revision test'), 2)
