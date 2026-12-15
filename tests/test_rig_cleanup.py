"""Rig cleanup (ops/rig_cleanup.sh): only the factory's own leftovers go. A fake docker; real directories."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'ops' / 'rig_cleanup.sh'
IMAGES = '''gflo-svc-control 20261210t1 2026-12-10 10:00:00 +0200 EET
gflo-svc-control 20261211t1 2026-12-11 10:00:00 +0200 EET
gflo-svc-control 20261212t1 2026-12-12 10:00:00 +0200 EET
gflo-svc-control 20261213t1 2026-12-13 10:00:00 +0200 EET
gflo-svc-control 20261214t1 2026-12-14 10:00:00 +0200 EET
gflo-svc-tipcalc 20261214t2 2026-12-14 19:00:00 +0200 EET
gflo-image 13039f3 2026-12-12 10:00:00 +0200 EET
gflo-image 16b0330 2026-12-11 10:00:00 +0200 EET
vllm/vllm-openai v0.35.0 2026-11-01 10:00:00 +0200 EET
'''


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class RigCleanup(unittest.TestCase):
    def test_only_old_factory_images_and_old_run_clones_go(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'bin').mkdir()
            (d / 'images.txt').write_text(IMAGES)
            # the oldest control image is still used by a container (a rollback): it stays although it is not newest
            (d / 'bin' / 'docker').write_text(f'''#!/bin/sh
echo "$*" >> {d}/docker.log
case "$1" in
  ps) echo "gflo-svc-control:20261210t1"; echo "python:3.12-slim" ;;
  images) cat {d}/images.txt ;;
esac
''')
            (d / 'bin' / 'docker').chmod(0o755)
            changes = d / 'changes'
            old, new, running = changes / 'o-a-1' / '100', changes / 'o-a-2' / '200', changes / 'o-a-3' / '300'
            for run in (old, new, running):
                for sub in ('repo', 'state/abc/workspace', 'state/abc/attempts/1/workspace', 'engine/queue/integration',
                            'engine/queue-r2/integration'):
                    (run / sub).mkdir(parents=True)
                (run / 'status.json').write_text('{}')
                (run / 'engine' / 'record.json').write_text('{}')
            (running / 'pid').write_text(str(os.getpid()))
            month_ago = time.time() - 30 * 86400
            for run in (old, running):
                os.utime(run, (month_ago, month_ago))
            env = dict(os.environ, PATH=f'{d / "bin"}:{os.environ["PATH"]}', GFLO_CHANGES=str(changes), HOME=str(d))
            done = subprocess.run(['bash', str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            removed = [l.split()[1] for l in (d / 'docker.log').read_text().splitlines() if l.startswith('rmi ')]
            self.assertEqual(removed, ['gflo-svc-control:20261211t1'])  # newest 3 kept, the used one kept, others untouched
            self.assertIn('image prune -f', (d / 'docker.log').read_text())
            for sub in ('repo', 'state/abc/workspace', 'state/abc/attempts/1/workspace', 'engine/queue/integration',
                        'engine/queue-r2/integration'):
                self.assertFalse((old / sub).exists(), sub)
                self.assertTrue((new / sub).exists(), sub)  # recent run untouched
                self.assertTrue((running / sub).exists(), sub)  # a running build is never touched
            self.assertTrue((old / 'status.json').exists() and (old / 'engine' / 'record.json').exists())
            self.assertIn('MB freed', done.stdout)


if __name__ == '__main__':
    unittest.main()
