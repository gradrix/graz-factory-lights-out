"""The benchmark steward (ops/controller/steward.sh) wakes an agent session only when the queue needs one, reports every
session to the phone, and pauses itself after two failed sessions. ssh, claude and curl are stubs here."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops' / 'controller' / 'steward.sh'


@unittest.skipUnless(shutil.which('bash') and shutil.which('flock'), 'bash and flock needed')
class Steward(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.state, self.conf = self.home / 'state', self.home / 'conf'
        self.conf.mkdir()
        (self.conf / 'ntfy-token').write_text('t')
        repo = self.home / 'repo' / 'ops' / 'controller'
        repo.mkdir(parents=True)
        (repo / 'steward-prompt.md').write_text('prompt')
        self.stub('ssh', 'cat "$FAKE_PROBE"')
        self.stub('curl', 'for a; do last=$a; done; echo "$*" >> "$FAKE_NOTES"')
        # claude: writes $FAKE_STATUS (if any) to the status file the prompt names, exits $FAKE_RC
        self.stub('claude', 'echo run >> "$FAKE_RUNS"; [ -n "$FAKE_STATUS" ] && echo "$FAKE_STATUS" > "$GFLO_STEWARD_STATE/status"; exit ${FAKE_RC:-0}')
        self.probe = self.home / 'probe'

    def stub(self, name, body):
        (self.bin / name).write_text('#!/bin/sh\n' + body + '\n')
        (self.bin / name).chmod(0o755)

    def run_steward(self, probe, status='STEWARD: ok queued job 300, 9 h queued', rc=0, *args):
        self.probe.write_text(probe + '\n')
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', GFLO_REPO=str(self.home / 'repo'),
                   GFLO_STEWARD_STATE=str(self.state), GFLO_STEWARD_CONF=str(self.conf), FAKE_PROBE=str(self.probe),
                   FAKE_NOTES=str(self.home / 'notes'), FAKE_RUNS=str(self.home / 'runs'), FAKE_STATUS=status, FAKE_RC=str(rc))
        done = subprocess.run(['bash', str(SCRIPT), *args], env=env, cwd=self.home, capture_output=True, text=True, timeout=60)
        return done

    def sessions(self):
        return len((self.home / 'runs').read_text().split()) if (self.home / 'runs').exists() else 0

    def notes(self):
        return (self.home / 'notes').read_text() if (self.home / 'notes').exists() else ''

    def recent_session(self, ago=0):
        self.state.mkdir(exist_ok=True)
        (self.state / 'last_session').write_text(str(int(time.time()) - ago))

    def test_a_short_queue_starts_at_most_one_session_in_12_hours(self):
        # The owner accepts an idle GPU when no valuable work is left (2026-12-10): no session every 2 h for it.
        self.recent_session(3600)
        self.run_steward('alive=1 stop=0 jobs=0 pending_min=0 done=8 failed=0')
        self.assertEqual((self.sessions(), self.notes()), (0, ''))

    BUSY = 'alive=1 stop=0 jobs=5 pending_min=900 done=3 failed=0'

    def test_no_session_while_enough_work_is_queued(self):
        self.recent_session()
        self.run_steward(self.BUSY)
        self.assertEqual((self.sessions(), self.notes()), (0, ''))

    def test_a_session_when_little_work_is_queued(self):
        self.recent_session(13 * 3600)
        self.run_steward('alive=1 stop=0 jobs=1 pending_min=120 done=8 failed=0')
        self.assertEqual(self.sessions(), 1)
        self.assertIn('Priority: low', self.notes())
        self.assertIn('queued job 300', self.notes())

    def test_a_session_when_a_job_failed_and_only_once_for_it(self):
        self.recent_session()
        self.run_steward('alive=1 stop=0 jobs=5 pending_min=900 done=3 failed=1')
        self.run_steward('alive=1 stop=0 jobs=5 pending_min=900 done=3 failed=1')
        self.assertEqual(self.sessions(), 1)

    def test_a_session_when_the_queue_died_but_not_when_it_was_stopped(self):
        self.recent_session()
        self.run_steward('alive=0 stop=1 jobs=5 pending_min=900 done=3 failed=0')
        self.assertEqual(self.sessions(), 0)
        self.run_steward('alive=0 stop=0 jobs=5 pending_min=900 done=3 failed=0')
        self.assertEqual(self.sessions(), 1)

    def test_a_daily_review_even_when_busy(self):
        self.run_steward(self.BUSY)
        self.assertEqual(self.sessions(), 1)

    def test_attention_pages_with_high_priority(self):
        self.run_steward(self.BUSY, status='STEWARD: attention gate 110 contradicts the screen; see the plan')
        self.assertIn('Priority: high', self.notes())
        self.assertIn('gate 110 contradicts', self.notes())

    def test_a_session_without_a_status_line_is_a_failure_and_two_pause_the_steward(self):
        self.run_steward(self.BUSY, status='')
        self.assertIn('Priority: high', self.notes())
        self.assertFalse((self.conf / 'steward-paused').exists())
        (self.state / 'last_session').unlink()
        self.run_steward(self.BUSY, status='STEWARD: ok but exited badly', rc=1)
        self.assertTrue((self.conf / 'steward-paused').exists())
        self.assertIn('Priority: urgent', self.notes())
        before = self.sessions()
        (self.state / 'last_session').unlink()
        self.run_steward(self.BUSY)
        self.assertEqual(self.sessions(), before)  # paused: no more sessions

    def test_a_success_resets_the_failure_count(self):
        self.run_steward(self.BUSY, status='')
        (self.state / 'last_session').unlink()
        self.run_steward(self.BUSY)
        (self.state / 'last_session').unlink()
        self.run_steward(self.BUSY, status='')
        self.assertFalse((self.conf / 'steward-paused').exists())

    def test_unexpected_probe_output_never_reaches_eval(self):
        done = self.run_steward('alive=1 stop=0; touch /tmp/pwned jobs=1 pending_min=1 done=0 failed=0')
        self.assertEqual(self.sessions(), 0)
        self.assertIn('bad probe', self.notes())
        self.assertFalse((self.home / 'jobs=1').exists())  # `touch` from the probe text would create it here (cwd)
        self.assertNotEqual(done.returncode, 0)

    def test_probe_mode_runs_nothing(self):
        done = self.run_steward('alive=1 stop=0 jobs=1 pending_min=10 done=0 failed=0', 'STEWARD: ok x', 0, '--probe')
        self.assertIn('session: less than', done.stdout)
        self.assertEqual(self.sessions(), 0)

    def test_the_probe_works_on_an_empty_queue_whatever_the_rig_login_shell(self):
        # The rig's login shell is zsh, which fails a glob that matches nothing ("no matches found"): with an empty
        # queue the probe died and the steward reported the rig unreachable (2026-12-11). The stub runs a remote
        # command string with a glob the way zsh does on an empty queue (abort) and a script on stdin with plain bash, as `bash -s` does.
        rig_home = self.home / 'righome'
        for sub in ('jobs', 'done', 'failed'):
            (rig_home / 'rolebench' / 'queue' / sub).mkdir(parents=True)
        self.stub('ssh', 'for a; do last=$a; done\n'
                         f'if [ "$last" = -s ] || [ "$last" = "bash -s" ]; then HOME={rig_home} exec bash -s\n'
                         f'else case "$last" in *"*"*) echo "zsh:1: no matches found: $last" >&2; exit 1;; esac; HOME={rig_home} exec bash -c "$last"; fi')
        done = self.run_steward('', 'STEWARD: ok x', 0, '--probe')
        self.assertNotIn('unreachable', done.stdout + done.stderr)
        self.assertIn('alive=0 stop=0 jobs=0 pending_min=0', done.stdout)


if __name__ == '__main__':
    unittest.main()
