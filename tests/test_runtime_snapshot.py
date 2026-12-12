import json
from pathlib import Path
import tempfile
import unittest
try:
    from ops.apps.runtime_snapshot import snapshot
except ModuleNotFoundError as exc:
    if exc.name != 'yaml':
        raise
    snapshot = None


@unittest.skipIf(snapshot is None, 'owner snapshot requires PyYAML')
class RuntimeSnapshotTests(unittest.TestCase):
    def test_population_and_privacy(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            base = repo / 'ansible'
            (base / 'inventory').mkdir(parents=True)
            (base / 'host_vars').mkdir()
            (base / 'group_vars/all').mkdir(parents=True)
            (base / 'roles/widget/tasks').mkdir(parents=True)
            (base / 'inventory/hosts.ini').write_text('[fleet]\na ansible_password=TOP_SECRET\nb\n[all:children]\nfleet\n')
            (base / 'host_vars/a.yml').write_text('token: TOP_SECRET\ncaddy_mesh_apps_static:\n - {name: widget, upstream: "{{ tailscale_ipv4 }}:8080"}\n - {name: external, upstream: "other.lan:80"}\ncaddy_mesh_apps: "{{ caddy_mesh_apps_static + factory_services }}"\n')
            (base / 'group_vars/all/apps.yml').write_text('factory_services:\n - {name: extra, host: b, upstream: "b:8000", token: TOP_SECRET}\n')
            (base / 'app.yml').write_text('- hosts: fleet\n  roles: [widget]\n')
            (base / 'roles/widget/tasks/main.yml').write_text('- community.docker.docker_compose_v2:\n    project_src: /srv/widget\n')
            result = snapshot(repo)
            self.assertEqual({'a', 'b'}, {x['name'] for x in result['hosts']})
            services = result['services']
            self.assertEqual({'widget', 'external', 'extra'}, {x['name'] for x in services})
            self.assertTrue(any(x['host'] == 'b' and x['name'] == 'widget' and x['method'] == 'compose' for x in services))
            self.assertTrue(any(x['name'] == 'external' and x['host'] is None and x['state'] == 'ambiguous' for x in services))
            self.assertTrue(any(x['name'] == 'extra' and x['host'] == 'b' for x in services))
            self.assertNotIn('TOP_SECRET', json.dumps(result))
            self.assertNotIn('token', json.dumps(result))
            self.assertEqual(result, snapshot(repo))

    def test_missing_inventory_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                snapshot(Path(td))


class RuntimeZoneTests(unittest.TestCase):
    def test_exact_allowlist_and_logging(self):
        import subprocess
        script = Path(__file__).resolve().parents[1] / 'ops/apps/runtime_zone.sh'
        config = subprocess.check_output(['bash', str(script), 'config'], text=True)
        self.assertIn('dstdomain -n git.ts.vpn.lmgx.site prometheus.ts.vpn.lmgx.site', config)
        self.assertIn('dstdomain -n node-1.ts.vpn.lmgx.site', config)
        self.assertIn('http_access allow CONNECT secure tls_services\nhttp_access deny CONNECT', config)
        self.assertIn('http_access allow plain prometheus_direct\nhttp_access deny all', config)
        self.assertIn('access_log none', config)
        self.assertNotIn('allow all', config)

    def test_invalid_zone_cannot_dispatch_docker(self):
        import os
        import subprocess
        script = Path(__file__).resolve().parents[1] / 'ops/apps/runtime_zone.sh'
        result = subprocess.run(['bash', str(script), 'up'], env={**os.environ, 'GFLO_RUNTIME_ZONE': 'bad;zone'}, capture_output=True)
        self.assertEqual(2, result.returncode)
        self.assertIn(b'invalid runtime zone', result.stderr)


@unittest.skipIf(snapshot is None, 'owner snapshot requires PyYAML')
class CommittedSnapshotTests(unittest.TestCase):
    def test_cli_defaults_to_committed_source(self):
        import subprocess
        import sys
        script = Path(__file__).resolve().parents[1] / 'ops/apps/runtime_snapshot.py'
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / 'source'
            repo.mkdir()
            inventory = repo / 'ansible/inventory'
            inventory.mkdir(parents=True)
            (inventory / 'hosts.ini').write_text('[fleet]\ncommitted\n')
            def git(*args):
                return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL, text=True).strip()
            git('init')
            git('add', '.')
            git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-m', 'fixture')
            commit = git('rev-parse', 'HEAD')
            (inventory / 'hosts.ini').write_text('[fleet]\nuncommitted\n')
            out = Path(td) / 'catalog.json'
            subprocess.run([sys.executable, str(script), str(repo), '--out', str(out)], check=True)
            result = json.loads(out.read_text())
            self.assertEqual(['committed'], [x['name'] for x in result['hosts']])
            self.assertEqual({'commit': commit, 'dirty': False}, result['source'])
