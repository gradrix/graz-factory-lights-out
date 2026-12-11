"""The hybrid master's plan for a last attempt (ops/factory/master_plan.sh): what the hosted model is shown (no vault
contents, no secret-looking files, read-only), and what is accepted back (a plan object, a fenced one unwrapped)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops' / 'factory' / 'master_plan.sh'
# docker stand-in: network and egress calls succeed; the Codex run lists what the workspace holds, checks it is mounted
# read-only, and writes $FAKE/answer as Codex's last message.
DOCKER = r'''#!/bin/bash
echo "$*" >> "$FAKE/docker.log"
[ "$1" = run ] || exit 0
case " $* " in *" codex exec "*) ;; *) echo started; exit 0 ;; esac
for a in "$@"; do
  case "$a" in *:/codex-home) home=${a%:/codex-home} ;; *:/workspace:ro) ws=${a%:/workspace:ro} ;; esac
done
[ -n "$ws" ] || { echo "workspace not read-only" >&2; exit 3; }
(cd "$ws" && find . -type f | sort) > "$FAKE/files"
cat "$ws/group_vars/all.yml" > "$FAKE/vault_seen"
cat > "$FAKE/prompt"
cp "$FAKE/answer" "$home/last.md"
'''


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq') and shutil.which('git'), 'bash, jq and git needed')
class MasterPlan(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.fake, home, bin_ = self.root / 'fake', self.root / 'home', self.root / 'bin'
        for d in (self.fake, home / '.codex', bin_):
            d.mkdir(parents=True)
        (home / '.codex' / 'auth.json').write_text('{"tokens": {"refresh_token": "r"}}')
        (bin_ / 'docker').write_text(DOCKER)
        (bin_ / 'codex').write_text('#!/bin/sh\n')
        (bin_ / 'docker').chmod(0o755)
        (bin_ / 'codex').chmod(0o755)
        work = self.root / 'src'
        (work / 'group_vars').mkdir(parents=True)
        (work / 'app.py').write_text('print(1)\n')
        (work / 'group_vars' / 'all.yml').write_text('$ANSIBLE_VAULT;1.1;AES256\n6162\n')
        (work / '.env').write_text('TOKEN=x\n')
        (work / 'deploy.pem').write_text('key\n')
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-C', str(work)]
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True)
        subprocess.run(git + ['add', '-A'], check=True)
        subprocess.run(git + ['commit', '-qm', 'x'], check=True)
        subprocess.run(['git', 'clone', '-q', '--bare', str(work), str(self.root / 'forge' / 'o' / 'r.git')], check=True)
        (self.root / 'token').write_text('secret-token')
        (self.root / 'request.txt').write_text('Make it so.')
        (self.root / 'earlier.json').write_text('[{"run": "1", "outcome": "rejected"}]')
        self.env = dict(os.environ, PATH=f'{bin_}:{os.environ["PATH"]}', HOME=str(home), FAKE=str(self.fake),
                        FORGEJO_API=f'file://{self.root / "forge"}/api/v1', FORGEJO_TOKEN_FILE=str(self.root / 'token'),
                        TMPDIR=str(self.root))

    def plan(self, answer):
        (self.fake / 'answer').write_text(answer)
        out = self.root / 'plan.json'
        done = subprocess.run(['bash', str(SCRIPT), 'o/r', str(self.root / 'request.txt'), str(self.root / 'earlier.json'), str(out)],
                              env=self.env, capture_output=True, text=True, timeout=60)
        return done, (json.loads(out.read_text()) if out.exists() else None)

    def test_the_model_sees_the_code_without_secrets_and_its_fenced_plan_is_taken(self):
        done, plan = self.plan('```json\n{"steps": [{"id": "a", "objective": "do a"}], "different": "smaller"}\n```\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(plan, {'steps': [{'id': 'a', 'objective': 'do a'}], 'dependencies': [], 'different': 'smaller'})
        self.assertEqual((self.fake / 'files').read_text().split(), ['./app.py', './group_vars/all.yml'])
        self.assertEqual((self.fake / 'vault_seen').read_text(), '')  # vault emptied, .env and .pem gone
        prompt = (self.fake / 'prompt').read_text()
        self.assertIn('Make it so.', prompt)
        self.assertIn('"outcome": "rejected"', prompt)
        self.assertNotIn('secret-token', (self.fake / 'docker.log').read_text())
        self.assertIn('--network gflo-codex ', (self.fake / 'docker.log').read_text())  # only the OpenAI egress proxy out
        self.assertEqual(list(self.root.glob('gflo-master.*')), [])  # the checkout is removed

    def test_codex_is_found_in_the_users_bin_when_the_path_lacks_it(self):  # the loop's systemd PATH, 2026-12-11
        local = Path(self.env['HOME']) / '.local' / 'bin'
        local.mkdir(parents=True)
        (self.root / 'bin' / 'codex').rename(local / 'codex')
        done, plan = self.plan('{"steps": [{"id": "a", "objective": "do a"}], "different": "x"}')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'{local}:/opt/codex/bin:ro', (self.fake / 'docker.log').read_text())
        (local / 'codex').unlink()
        done, plan = self.plan('{"steps": [{"id": "a", "objective": "do a"}], "different": "x"}')
        self.assertEqual(done.returncode, 1)
        self.assertIn('codex not found', done.stderr)

    def test_an_answer_that_is_not_a_plan_is_refused(self):
        for answer in ('I could not decide.', '{"steps": []}', '{"steps": [{"id": "a", "objective": "b"}]}'):
            with self.subTest(answer):
                done, plan = self.plan(answer)
                self.assertEqual((done.returncode, plan), (1, None))
                self.assertIn("not a plan", done.stderr)


if __name__ == '__main__':
    unittest.main()
