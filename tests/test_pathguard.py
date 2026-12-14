"""Trusted path check (ops/controller/pathguard.sh, lab guard item 9): a change to a sensitive path by anyone but the
owner fails the required status trusted/paths; a workflow the factory wrote passes only when it stays on the untrusted
runner without secrets or job tokens (decision 007); every gflo-factory repository is guarded."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / 'ops' / 'controller' / 'pathguard.sh'
CURL = r'''import json, os, sys
fake = os.environ['FAKE']
args = sys.argv[1:]
url = next(a for a in args if a.startswith('http'))
method = args[args.index('-X') + 1] if '-X' in args else 'GET'
data = args[args.index('-d') + 1] if '-d' in args else None
routes = json.load(open(os.path.join(fake, 'routes.json')))
if method == 'POST':
    with open(os.path.join(fake, 'statuses.jsonl'), 'a') as log:
        log.write(json.dumps({'url': url, **json.loads(data)}) + '\n')
    print('{}'); sys.exit(0)
key = url.split('/api/v1/')[1]
if '/pulls/' in key and '/files' in key and 'page=1' not in key:
    print('[]'); sys.exit(0)
match = max((k for k in routes if key.startswith(k)), key=len, default=None)
if match is None:
    sys.exit(22)
value = routes[match]
print(value if isinstance(value, str) else json.dumps(value))
'''
CONFINED = 'on: [pull_request]\njobs:\n  test:\n    runs-on: untrusted\n    steps:\n      - run: pytest\n'


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq'), 'bash and jq needed')
class PathGuard(unittest.TestCase):
    def setUp(self):
        self.fake = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.fake)
        (self.fake / 'bin').mkdir()
        (self.fake / 'bin' / 'curl').write_text(f'#!{os.sys.executable}\n' + CURL)
        (self.fake / 'bin' / 'curl').chmod(0o755)
        (self.fake / 'token').write_text('t')
        self.routes = {'repos/search': {'data': [{'name': 'recipes', 'owner': {'login': 'gradrix'}},
                                                 {'name': 'theirs', 'owner': {'login': 'someone'}}]},
                       'repos/gradrix/home-lab/pulls?state=open': [], 'repos/gradrix/control-plane/pulls?state=open': [],
                       'repos/gradrix/recipes/pulls?state=open': []}

    def pr(self, repo, n, by, files, raw=None):
        self.routes[f'repos/gradrix/{repo}/pulls?state=open'] = [{'number': n, 'head': {'sha': f'sha{n}'}, 'user': {'login': by}}]
        self.routes[f'repos/gradrix/{repo}/commits/sha{n}/status'] = {'statuses': []}
        self.routes[f'repos/gradrix/{repo}/pulls/{n}/files?limit=50&page=1'] = [{'filename': f} for f in files]
        for path, text in (raw or {}).items():
            self.routes[f'repos/gradrix/{repo}/raw/{path}?ref=sha{n}'] = text

    def run_guard(self):
        (self.fake / 'routes.json').write_text(json.dumps(self.routes))
        env = dict(os.environ, PATH=f'{self.fake / "bin"}:{os.environ["PATH"]}', FAKE=str(self.fake),
                   FORGEJO_API='https://git.example/api/v1', FORGEJO_TOKEN_FILE=str(self.fake / 'token'))
        done = subprocess.run(['bash', str(GUARD)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        path = self.fake / 'statuses.jsonl'
        return {json.loads(l)['url'].rsplit('/', 1)[1]: json.loads(l) for l in path.read_text().splitlines()} if path.exists() else {}

    def test_a_confined_factory_workflow_passes_and_anything_else_sensitive_fails(self):
        self.pr('control-plane', 7, 'factory', ['.forgejo/workflows/ci.yml', 'app.py'], {'.forgejo/workflows/ci.yml': CONFINED})
        self.assertEqual(self.run_guard()['sha7']['state'], 'success')
        cases = {'trusted runner': CONFINED.replace('untrusted', 'docker'),
                 'a secret': CONFINED + '      - run: echo ${{ secrets.DEPLOY }}\n',
                 'job token': CONFINED + '      - run: curl -H "token ${{ github.token }}" x\n',
                 'base rights': CONFINED.replace('[pull_request]', '[pull_request_target]'),
                 'matrix runner': CONFINED.replace('untrusted', '${{ matrix.os }}'),
                 'second job elsewhere': CONFINED + '  more:\n    runs-on: self-hosted\n'}
        for n, (label, text) in enumerate(cases.items(), 10):
            with self.subTest(label):
                self.pr('control-plane', n, 'factory', ['.forgejo/workflows/ci.yml'], {'.forgejo/workflows/ci.yml': text})
                self.assertEqual(self.run_guard()[f'sha{n}']['state'], 'failure')

    def test_other_sensitive_paths_and_other_authors_still_fail(self):
        self.pr('control-plane', 7, 'factory', ['.forgejo/workflows/ci.yml', '.githooks/pre-commit'], {'.forgejo/workflows/ci.yml': CONFINED})
        self.assertEqual(self.run_guard()['sha7']['state'], 'failure')
        self.pr('control-plane', 8, 'mallory', ['.forgejo/workflows/ci.yml'], {'.forgejo/workflows/ci.yml': CONFINED})
        self.assertEqual(self.run_guard()['sha8']['state'], 'failure')
        self.pr('control-plane', 10, 'factory', ['.github/workflows/ci.yml'], {'.github/workflows/ci.yml': CONFINED})
        self.assertEqual(self.run_guard()['sha10']['state'], 'failure')  # only Forgejo workflows can be confined
        self.pr('control-plane', 9, 'gradrix', ['.forgejo/workflows/ci.yml'], {'.forgejo/workflows/ci.yml': 'anything'})
        self.assertEqual(self.run_guard()['sha9']['state'], 'success')

    def test_a_factory_test_about_secrets_passes_but_secret_files_and_structural_paths_do_not(self):
        # control-plane#23 (2026-12-14): a test that secrets are redacted failed the check by its name alone
        self.pr('control-plane', 7, 'factory', ['tests/atoms/test_escaped_secret_redaction.py', 'app.py'])
        self.assertEqual(self.run_guard()['sha7']['state'], 'success')
        cases = {'secret material': ['config/secrets.yml'], 'test-named data': ['tests/secrets.json'],
                 'not a test module': ['tests/secret_values.py'], 'test outside tests': ['test_secret.py'],
                 'hooks folder': ['.githooks/tests/test_secret.py'], 'owner-only home-lab path': None}
        for n, (label, files) in enumerate(cases.items(), 10):
            with self.subTest(label):
                repo = 'control-plane'
                if files is None:
                    repo, files = 'home-lab', ['ansible/inventory/tests/test_secret.py']
                self.pr(repo, n, 'factory', files)
                self.assertEqual(self.run_guard()[f'sha{n}']['state'], 'failure')
                self.routes[f'repos/gradrix/{repo}/pulls?state=open'] = []
        self.pr('control-plane', 20, 'mallory', ['tests/test_secret.py'])  # the exemption is the factory's only
        self.assertEqual(self.run_guard()['sha20']['state'], 'failure')

    def test_every_factory_repository_of_the_owner_is_guarded(self):
        self.pr('recipes', 3, 'factory', ['.githooks/pre-commit'])
        self.assertEqual(self.run_guard()['sha3']['state'], 'failure')


if __name__ == '__main__':
    unittest.main()
