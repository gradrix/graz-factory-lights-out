"""Distribution policy without a daemon, git checkout or network."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class CpuCheck(unittest.TestCase):
    def run_case(self, mode):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name, body in {
                'git': """
case "$1" in
    write-tree) echo staged-tree ;;
    archive) if [ "$MODE" = staged ] && [ "$2" != staged-tree ]; then exit 1; fi; echo snapshot ;;
    rev-parse) echo aabb ;;
    ls-remote) test "$MODE" != staged || exit 1; echo "${PUBLIC:-aabb} refs/heads/main" ;;
esac
""",
                'ssh': """
case "$*" in *azure-vm*) exec docker --host ;; esac
echo "$*" | grep -Eq "cpu-checks/[0-9]{10}-[0-9]+" || exit 1
cat >>"$REPORTS"
""",
                'docker': """
read -r data
test "$data" = snapshot || exit 2
echo "$1" >>"$CALLS"
if [ "$1" = --host ]; then
    case "$MODE" in
        offline) exit 125 ;;
        mismatch) echo 'suite= different 4' ;;
        failed) echo 'suite= discovery 4'; exit 1 ;;
        empty) exit 0 ;;
    esac
fi
printf 'suite= discovery 4\\nRan 2 tests in 0s\\nOK\\n'
""",
            }.items():
                script = root / name
                script.write_text('#!/bin/sh\n' + body)
                script.chmod(0o755)
            calls = root / 'calls'
            calls.touch()
            env = dict(os.environ, PATH=d + ':' + os.environ['PATH'], MODE=mode,
                       PUBLIC='other' if mode == 'private' else 'aabb', CALLS=str(calls))
            env['GFLO_CPU_PLACEMENT'] = 'local' if mode == 'local' else 'distributed'
            reports = root / 'reports'
            env.update(GFLO_CPU_SHARDS='5' if mode == 'wide' else '2', GFLO_CPU_REPORT='1', REPORTS=str(reports))
            command = ["bash", "ops/factory/cpu_check.sh"]
            if mode == "staged":
                command.append("--staged")
            result = subprocess.run(command, env=env,
                                    capture_output=True, timeout=10)
            if mode == 'online':
                lines = reports.read_text().splitlines()
                self.assertEqual(len(lines), 4)
                self.assertRegex(reports.read_text(), r'aabb azure-vm passed [0-9]+ 2 0')
            if mode == 'private':
                self.assertFalse(reports.exists())
            return result.returncode, sorted(calls.read_text().splitlines())

    def test_staged_verification_archives_the_index_without_public_lookup(self):
        self.assertEqual(self.run_case("staged"), (0, ["--host", "run"]))

    def test_only_published_head_can_run(self):
        self.assertEqual(self.run_case('local'), (0, ['run', 'run']))
        self.assertEqual(self.run_case('wide'), (0, ['--host'] * 4 + ['run']))
        self.assertEqual(self.run_case('private'), (1, []))
        self.assertEqual(self.run_case('online'), (0, ['--host', 'run']))

    def test_offline_worker_falls_back_but_test_failures_stand(self):
        self.assertEqual(self.run_case('offline'), (0, ['--host', 'run', 'run']))
        for mode in ('failed', 'empty', 'mismatch'):
            self.assertEqual(self.run_case(mode), (1, ['--host', 'run']))
