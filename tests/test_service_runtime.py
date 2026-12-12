import json
import os
import tempfile
import unittest
from pathlib import Path

from ops.apps import runtime


class RuntimePolicy(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = self.root / 'runtime.env'
        self.env.write_text('READ_TOKEN=private-value\n')
        self.env.chmod(0o600)
        self.inventory = self.root / 'inventory.json'
        self.inventory.write_text('{"hosts": ["test"]}')
        self.policy = {'repo': 'owner/app', 'name': 'control', 'network': 'gflo-control-runtime', 'env_file': str(self.env),
                       'mounts': [{'source': str(self.inventory), 'target': '/run/gflo/inventory.json'}]}
        self.path = self.root / 'policy.json'

    def load(self):
        self.path.write_text(json.dumps(self.policy))
        self.path.chmod(0o600)
        return runtime.load(self.path, 'owner/app')

    def test_owner_policy_is_repo_bound_and_does_not_read_or_expose_secret_values(self):
        policy = self.load()
        self.assertEqual(policy['name'], 'control')
        self.assertNotIn('private-value', json.dumps(policy))
        self.assertEqual(policy['protected_env'], ['READ_TOKEN'])
        args = runtime.arguments(policy)
        self.assertIn('--env-file', args)
        self.assertIn('readonly', ' '.join(args))
        with self.assertRaisesRegex(ValueError, 'repository'):
            runtime.load(self.path, 'owner/another')

    def test_public_env_files_and_mounts_over_code_or_host_paths_are_refused(self):
        self.env.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'private'):
            self.load()
        self.env.chmod(0o600)
        for target in ('/app', '/etc', '/run/gflo/../../app', '/run/gflo/..'):
            self.policy['mounts'][0]['target'] = target
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.load()

    def test_missing_policy_is_no_grant_and_secret_mount_symlinks_are_refused(self):
        self.assertIsNone(runtime.load(self.root / 'absent', 'owner/app'))
        symlink = self.root / 'linked.env'
        symlink.symlink_to(self.env)
        self.policy['env_file'] = str(symlink)
        with self.assertRaises(ValueError):
            self.load()
