"""Deploy a factory-built service (product decision 007): build, stage, switch, check, roll back. Runs on the rig.

  serve.py deploy NAME --repo OWNER/REPO [--commit SHA] [--out DIR]
  serve.py status

The repository declares how it runs in `deploy.json` at its top: {"command": ["python", "-m", "pkg"], "port": 8000,
"health": "/health", "smoke": {"path": "/", "status": 200, "contains": "expected content"},
"env": {"KEY": "plain value"}} (env optional, never secrets). Then:
1. build: the commit is cloned (factory token, read only) and built with a fixed recipe: python:3.12-slim,
   `pip install .`, run as nobody. The repository's own Dockerfile, if any, is not used.
2. stage: the image runs on an internal Docker network (no internet, no backing systems) with the production
   container limits; readiness must answer HTTP 200 and its user operation match status/body
   (Host: NAME.ts.vpn.lmgx.site). A failure stops here.
3. switch: the live container `gflo-svc-NAME` is replaced: read-only root, /tmp in memory, every capability dropped,
   1 GB memory, 256 processes, published only on the rig's mesh address (MESH_IP:PORT, port from the services file).
4. check: the health path through the mesh address; on failure the previous image goes back (or the service is
   stopped if there was none) and is checked again.
Every attempt is appended to ~/gflo-apps/services.jsonl; ports and the live image per service: ~/gflo-apps/services.json.
"""
import argparse
import datetime
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parent / 'factory'))
from ops.apps import runtime as service_runtime  # noqa: E402

MESH_IP = '100.64.0.5'                 # the rig on the mesh (home-lab inventory monster-gaming-pc)
DOMAIN = 'ts.vpn.lmgx.site'
BASE_IMAGE = 'python:3.12-slim'
STATE = Path.home() / 'gflo-apps'
FIRST_PORT = 18100
NAME = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?$')
RESERVED = {'git', 'grafana', 'prometheus', 'homeassistant', 'zigbee2mqtt', 'immich', 'coach', 'remoteterm', 'lights',
            'floorsucker', 'node-1', 'node-2', 'acer', 'leds', 'azure-vm', 'monster-gaming-pc', 'ntfy', 'api', 'www'}
ENV_KEY = re.compile(r'^[A-Z][A-Z0-9_]{0,40}$')
SECRET = re.compile(r'(TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL)', re.I)
LOOPBACK = re.compile(r'(127(\.\d{1,3}){3}|localhost|::1|\[::1\])(:\d+)?', re.I)  # a listen address nobody outside the container reaches
DOOR_PORT = 8080
# The door of a service on an owner's isolated runtime network (--internal: Docker publishes no ports there, so the
# mesh could not reach the app; control-plane PR 10, 2026-12-12): a trusted forwarder on the default bridge publishes
# the mesh port and passes TCP to the app over the runtime network. The app itself keeps no route out.
DOOR = """import asyncio, sys
host, port, listen = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()
async def serve(reader, writer):
    try:
        app_reader, app_writer = await asyncio.open_connection(host, port)
    except OSError:
        writer.close()
        return
    await asyncio.gather(pipe(reader, app_writer), pipe(app_reader, writer))
async def main():
    server = await asyncio.start_server(serve, '0.0.0.0', listen)
    async with server:
        await server.serve_forever()
asyncio.run(main())
"""
LIMITS = ['--read-only', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m', '--cap-drop', 'ALL', '--security-opt',
          'no-new-privileges', '--memory', '1g', '--memory-swap', '1g', '--pids-limit', '256', '--user', '65534:65534']
DOCKERFILE = f'''FROM {BASE_IMAGE}
WORKDIR /app
COPY app/ /app/
RUN pip install --no-cache-dir --disable-pip-version-check . && rm -rf /root/.cache
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
'''


class ServeError(RuntimeError):
    pass


# What a factory planner is told about deploy.json (ops/factory/loop.py), from this check so the two cannot drift: a test
# runs manifest() on the example. gflo#4 (2026-12-14) wrote a deploy.json without it and spent all three revision rounds
# on one refused field at a time (start, then command's form, then port; smoke would have been next).
MANIFEST_EXAMPLE = {'command': ['python3', 'app.py'], 'port': 8000, 'health': '/health',
                    'smoke': {'path': '/', 'status': 200, 'contains': 'Upcoming'}}
MANIFEST_SPEC = ('deploy.json, how the factory deploys the service, must look like ' + json.dumps(MANIFEST_EXAMPLE) +
                 ': "command" = a list of 1-20 strings that starts the service, which listens on 0.0.0.0 (all '
                 'interfaces, never 127.0.0.1 or localhost); "port" = the number it listens on, 1024-65535; "health" = a '
                 'path answering 200 while it is up; "smoke" = one operation a user does after deploy: a path, a 2xx '
                 'status and text the answer contains; optional "env" = at most 20 plain UPPER_CASE settings, no secrets.')


def manifest(src, name):
    """deploy.json of SRC, checked; NAME is the service name (https://NAME.ts.vpn.lmgx.site)."""
    if not NAME.match(name) or name in RESERVED:
        raise ServeError(f'service name {name!r} is not allowed (lowercase letters, digits and -, not a lab name)')
    path = Path(src) / 'deploy.json'
    if not path.is_file():
        raise ServeError('the repository has no deploy.json (command, port, health) describing how it runs')
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise ServeError(f'deploy.json is not JSON: {error}') from error
    command, port, health, env = data.get('command'), data.get('port'), data.get('health', '/'), data.get('env', {})
    if not isinstance(command, list) or not 1 <= len(command) <= 20 or not all(isinstance(c, str) and c for c in command):
        raise ServeError('deploy.json "command" must be a list of 1-20 strings')
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ServeError('deploy.json "port" must be a number from 1024 to 65535')
    if not isinstance(health, str) or not re.fullmatch(r'/[A-Za-z0-9._~/-]{0,100}', health):
        raise ServeError('deploy.json "health" must be a path such as /health')
    if not isinstance(env, dict) or len(env) > 20:
        raise ServeError('deploy.json "env" must be an object of at most 20 plain settings')
    for key, value in env.items():
        if not ENV_KEY.match(key) or not isinstance(value, str) or len(value) > 200 or '\n' in value:
            raise ServeError(f'deploy.json env {key!r}: upper-case name and a one-line value of at most 200 characters')
        if SECRET.search(key):
            raise ServeError(f'deploy.json env {key!r} looks like a secret; secrets never go in a repository')
    for where, value in [(f'command {c!r}', c) for c in command] + [(f'env {k!r}', v) for k, v in env.items()]:
        if LOOPBACK.fullmatch(value) or LOOPBACK.fullmatch(value.split('=', 1)[-1]):
            raise ServeError(f'deploy.json {where} is {value!r}: the service runs in its own container and is reached from '
                             f'outside it, so it must listen on 0.0.0.0 (all interfaces), not on loopback')
    smoke = data.get('smoke')
    if not isinstance(smoke, dict) or not isinstance(smoke.get('path'), str) or not re.fullmatch(
            r'/[A-Za-z0-9._~/-]{0,100}', smoke['path']) or type(smoke.get('status')) is not int or not 200 <= smoke['status'] < 300 or \
            not isinstance(smoke.get('contains'), str) or not smoke['contains'].strip() or len(smoke['contains']) > 200:
        raise ServeError('deploy.json "smoke" needs a user-operation path, a 2xx status and non-empty "contains" text (at most 200 characters)')
    return {'command': command, 'port': port, 'health': health, 'env': env, 'smoke': smoke}


def run(command, timeout=900):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {timeout} s'
    return result.returncode, (result.stdout + result.stderr)[-4000:]


class Docker:
    """Production effects: Docker on the rig."""

    def build(self, src, image):
        with tempfile.TemporaryDirectory() as context:
            shutil.copytree(src, Path(context) / 'app', ignore=shutil.ignore_patterns('.git', 'Dockerfile', '.dockerignore'))
            (Path(context) / 'Dockerfile').write_text(DOCKERFILE)
            code, out = run(['docker', 'build', '--pull=false', '-t', image, context], timeout=1800)
        if code:
            raise ServeError('build failed:\n' + out[-2000:])

    def stage(self, name, image, spec):
        tag = os.urandom(4).hex()
        network, server = f'gflo-svc-stage-{tag}', f'gflo-svc-stage-{tag}-app'
        try:
            run(['docker', 'network', 'create', '--internal', network])
            code, out = run(['docker', 'run', '-d', '--name', server, '--network', network, '--network-alias', 'stage',
                             *LIMITS, *env_args(spec), image, *spec['command']])
            if code:
                return False, out
            ok, detail = self.probe_service(f'http://stage:{spec["port"]}', name, spec, ['--network', network])
            return ok, detail + '\n' + run(['docker', 'logs', '--tail', '40', server])[1]
        finally:
            run(['docker', 'rm', '-f', server])
            run(['docker', 'network', 'rm', network])

    def probe(self, url, name, extra=(), tries=30, *, expected=200, contains=''):
        """Readiness/user-operation contract; redirects and authorization errors fail closed."""
        script = ('import sys, urllib.request, urllib.error\n'
                  'class NoRedirect(urllib.request.HTTPRedirectHandler):\n'
                  '    def redirect_request(self, *args, **kwargs): return None\n'
                  'opener = urllib.request.build_opener(NoRedirect)\n'
                  f'r = urllib.request.Request({url!r}, headers={{"Host": "{name}.{DOMAIN}"}})\n'
                  'try:\n    response = opener.open(r, timeout=10)\n'
                  '    code, body = response.status, response.read(65536).decode("utf-8", errors="replace")\n'
                  'except urllib.error.HTTPError as e:\n    code, body = e.code, ""\n'
                  f'print(code); sys.exit(0 if code == {expected!r} and {contains!r} in body else 1)\n')
        out = ''
        for _ in range(tries):
            code, out = run(['docker', 'run', '--rm', *extra, BASE_IMAGE, 'python', '-c', script], timeout=60)
            if code == 0:
                return True, f'{url} answered {out.strip()}'
            time.sleep(2)
        return False, f'{url} did not meet status/body contract (expected {expected}): {out[-500:]}'

    def probe_service(self, origin, name, spec, extra=()):
        ready, detail = self.probe(origin + spec['health'], name, extra)
        if not ready:
            return False, detail
        smoke = spec.get('smoke')
        if not smoke:  # an old release's retained contract, only during recovery
            return True, detail
        ok, operation = self.probe(origin + smoke['path'], name, extra,
                                   expected=smoke['status'], contains=smoke['contains'])
        return ok, detail + '\n' + operation

    def live_image(self, name):
        code, out = run(['docker', 'inspect', '--format', '{{.Config.Image}}', f'gflo-svc-{name}'])
        return out.strip() if code == 0 else None

    def switch(self, name, image, spec, host_port):
        app, door = f'gflo-svc-{name}', f'gflo-svc-{name}-door'
        run(['docker', 'rm', '-f', app, door])
        if image is None:
            return
        isolated = (spec.get('runtime') or {}).get('network')
        publish = [] if isolated else ['-p', f'{MESH_IP}:{host_port}:{spec["port"]}']
        code, out = run(['docker', 'run', '-d', '--name', app, '--restart', 'unless-stopped', *LIMITS, *publish,
                         *service_runtime.arguments(spec.get('runtime')), *env_args(spec), image, *spec['command']])
        if code:
            raise ServeError(f'starting {image} failed: {out[-1000:]}')
        if isolated:
            code, out = run(['docker', 'run', '-d', '--name', door, '--restart', 'unless-stopped', *LIMITS,
                             '-p', f'{MESH_IP}:{host_port}:{DOOR_PORT}', BASE_IMAGE, 'python', '-c', DOOR,
                             app, str(spec['port']), str(DOOR_PORT)])
            if not code:
                code, out = run(['docker', 'network', 'connect', isolated, door])
            if code:
                raise ServeError(f'starting the door of {name} failed: {out[-1000:]}')

    def check(self, name, spec, host_port):
        return self.probe_service(f'http://{MESH_IP}:{host_port}', name, spec, ['--network', 'host'])


def env_args(spec):
    return [a for key, value in spec['env'].items() for a in ('-e', f'{key}={value}')]


def deploy(name, src, docker, *, state=STATE, release=None, runtime=None):
    """Build, stage, switch, check, roll back. Returns the log entry; raises ServeError when the new release is not live."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _deploy(name, src, docker, state=state, release=release, runtime=runtime)


def _deploy(name, src, docker, *, state, release, runtime):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    services_path = state / 'services.json'
    services = json.loads(services_path.read_text()) if services_path.exists() else {}
    entry = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), 'service': name}

    def record(status, **values):
        entry.update(values, status=status)
        with (state / 'services.jsonl').open('a') as log:
            log.write(json.dumps(entry) + '\n')
        return entry

    try:
        spec = manifest(src, name)
        if runtime:
            if set(spec['env']) & set(runtime.get('protected_env', [])):
                raise ServeError('deploy.json cannot override an owner-supplied runtime setting')
            spec['runtime'] = runtime  # owner grant, never read from generated deploy.json
    except ServeError as error:
        record('refused', output=str(error))
        raise
    release = release or datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dt%H%M%Sz')
    image = f'gflo-svc-{name}:{release}'
    entry['image'] = image
    try:
        docker.build(src, image)
    except ServeError as error:
        record('build_failed', output=str(error)[-1500:])
        raise
    ok, out = docker.stage(name, image, spec)
    if not ok:
        record('stage_failed', output=out[-1500:])
        raise ServeError('the service did not come up healthy on staging (no backing systems, production limits):\n' + out[-2500:])
    known = services.get(name, {})
    host_port = known.get('host_port') or max([FIRST_PORT - 1] + [s['host_port'] for s in services.values()]) + 1
    previous, previous_spec = docker.live_image(name), known.get('spec')
    entry.update(previous=previous, host_port=host_port, health=spec['health'], smoke=spec['smoke'])
    if previous and (not previous_spec or known.get('image') != previous):
        record('refused', output='live image has no matching retained rollback configuration')
        raise ServeError('live image has no matching retained rollback configuration; reconcile it before replacing')
    try:
        docker.switch(name, image, spec, host_port)
        ok, out = docker.check(name, spec, host_port)
        if ok:
            services[name] = {'host_port': host_port, 'image': image, 'spec': spec, 'url': f'http://{MESH_IP}:{host_port}/'}
            temporary = services_path.with_suffix('.json.new')
            temporary.write_text(json.dumps(services, indent=1) + '\n')
            temporary.replace(services_path)
            return record('live', url=services[name]['url'])
    except (Exception, KeyboardInterrupt) as error:
        out = f'{type(error).__name__}: {error}'
    try:
        docker.switch(name, previous, previous_spec or spec, host_port)
        healthy = docker.check(name, previous_spec or spec, host_port)[0] if previous else None
        if previous and not healthy:
            raise ServeError('previous release did not recover its readiness contract')
    except (Exception, KeyboardInterrupt) as error:
        record('rollback_failed', output=(out + '\n' + str(error))[-1500:])
        raise ServeError(f'ROLLBACK FAILED for {name}: {error}') from error
    # A failed state write must not leave the replacement recorded as live after recovery.
    if services.get(name, {}) != known:
        if known:
            services[name] = known
        else:
            services.pop(name, None)
        temporary = services_path.with_suffix('.json.new')
        temporary.write_text(json.dumps(services, indent=1) + '\n')
        temporary.replace(services_path)
    record('rolled_back', output=out[-1500:], previous_healthy=healthy)
    raise ServeError(f'{name} failed its health check after the switch; rolled back to {previous or "stopped"}:\n{out[-1500:]}')


def checkout(repo, commit, target, token, api):
    import request  # ops/factory/request.py: the factory token reaches git through its environment, never argv
    url = f'{api.removesuffix("/api/v1")}/{repo}.git'
    subprocess.run(['git', 'clone', '-q', url, str(target)], check=True, capture_output=True, env=request.auth(token))
    if commit:
        subprocess.run(['git', '-C', str(target), 'checkout', '-q', commit], check=True, capture_output=True)
    return subprocess.run(['git', '-C', str(target), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    d = sub.add_parser('deploy')
    d.add_argument('name')
    d.add_argument('--repo', required=True)
    d.add_argument('--commit')
    d.add_argument('--out', help='write the outcome here as status.json')
    d.add_argument('--api', default='https://git.ts.vpn.lmgx.site/api/v1')
    d.add_argument('--token-file', default='~/.local/state/forgejo/factory-token')
    d.add_argument('--runtime-directory', default='~/.config/gflo/runtime', help='owner-managed repository grants; never a generated checkout')
    sub.add_parser('status')
    args = parser.parse_args(argv)
    if args.command == 'status':
        path = STATE / 'services.json'
        print(path.read_text() if path.exists() else '{}')
        return 0
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / 'status.json').write_text(json.dumps({'phase': 'deploying'}) + '\n')
    try:
        if not re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', args.repo):
            raise ServeError('invalid repository name')
        policy = service_runtime.load(Path(args.runtime_directory).expanduser() / (args.repo.replace('/', '-') + '.json'), args.repo)
        name = policy['name'] if policy else args.name
        with tempfile.TemporaryDirectory() as scratch:
            token = Path(args.token_file).expanduser().read_text().strip()
            commit = checkout(args.repo, args.commit, Path(scratch) / 'src', token, args.api)
            result = dict(deploy(name, Path(scratch) / 'src', Docker(), runtime=policy), commit=commit, phase='live')
    except (ServeError, subprocess.CalledProcessError, OSError, ValueError) as error:
        detail = getattr(error, 'stderr', '') or str(error)
        result = {'phase': 'failed', 'error': (detail if isinstance(detail, str) else detail.decode(errors='replace'))[-1500:]}
    if out:
        (out / 'status.json').write_text(json.dumps(result) + '\n')
    print(json.dumps(result))
    return 0 if result['phase'] == 'live' else 1


if __name__ == '__main__':
    sys.exit(main())
