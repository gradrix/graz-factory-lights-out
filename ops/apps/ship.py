"""Ship a static web app to https://NAME.apps.lmgx.site: validate, stage and test, deploy, test again, roll back.

  ship.py NAME SRC TESTS [--stage-only]

Runs on the rig (docs/operations.md, "Apps"). SRC holds the app's files (HTML, CSS, JS, images; index.html at the top).
TESTS holds pytest-playwright end-to-end tests that use the `page` fixture and relative URLs (`page.goto("/")`).
1. validate: allowed file types only, no hidden files or links, at most 10 MB.
2. stage: the same Caddy image and headers as production serve SRC on an internal Docker network (no internet);
   the tests run against it in the gflo-apps-e2e image. A failure stops here.
3. deploy: SRC is uploaded as a new release to azure-vm (/srv/apps/HOST/releases/ID, home-lab apps.yml) with the
   rig key ~/.ssh/gflo_apps, which can only rsync into /srv/apps; then HOST/current is switched to it.
4. the same tests run against the public URL. On failure `current` goes back to the previous release (or the app
   is taken offline if there was none) and the previous release is tested again.
   After a release goes live, releases beyond the newest KEEP are deleted (the live and previous ones always stay).
Every attempt is appended to ~/gflo-apps/deploys.jsonl.
"""
import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

DOMAIN = 'apps.lmgx.site'
SERVER = 'appdeploy@20.123.66.197'
KEY = Path.home() / '.ssh' / 'gflo_apps'
CADDY_IMAGE = 'caddy:2.11.7-alpine'  # home-lab roles/ntfy caddy_image
E2E_IMAGE = 'gflo-apps-e2e'          # Playwright python v1.65.3 + pytest-playwright (ops/apps/README in docs/operations.md)
RSYNC_IMAGE = 'gflo-apps-rsync'      # alpine + rsync + openssh-client
LOG = Path.home() / 'gflo-apps' / 'deploys.jsonl'
KEEP = 3                           # releases kept per app after a successful deploy
NAME = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?$')
RESERVED = {'www', 'api', 'admin', 'mail', 'ntfy', 'vpn', 'photos', 'files'}
ALLOWED = {'.html', '.css', '.js', '.mjs', '.json', '.svg', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.txt',
           '.woff2', '.webmanifest', '.mp3', '.ogg'}
MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 300
# Same as home-lab roles/ntfy/templates/Caddyfile.j2 (*.apps site); staging must refuse what production refuses.
CONTENT_POLICY = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                  "connect-src 'self'; font-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class ShipError(RuntimeError):
    pass


def validate(name, src):
    """Relative paths of the app's files; raises ShipError for anything that is not a plain static app."""
    if not NAME.match(name) or name in RESERVED:
        raise ShipError(f'app name {name!r}: lowercase letters, digits and inner dashes, at most 30, not {sorted(RESERVED)}')
    src = Path(src)
    if not (src / 'index.html').is_file():
        raise ShipError('index.html missing at the top of the app')
    files, total = [], 0
    for path in sorted(src.rglob('*')):
        relative = path.relative_to(src)
        if path.is_symlink():
            raise ShipError(f'{relative}: links are not shipped')
        if any(part.startswith('.') for part in relative.parts):
            raise ShipError(f'{relative}: hidden files are not shipped')
        if path.is_dir():
            continue
        if path.suffix.lower() not in ALLOWED:
            raise ShipError(f'{relative}: file type not allowed for a static app ({", ".join(sorted(ALLOWED))})')
        total += path.stat().st_size
        files.append(relative.as_posix())
    if total > MAX_BYTES or len(files) > MAX_FILES:
        raise ShipError(f'app too large: {len(files)} files, {total} bytes (limits {MAX_FILES}, {MAX_BYTES})')
    return files


def stage_caddyfile():
    return ('{\n    admin off\n    auto_https off\n}\n:8080 {\n    header {\n'
            f'        Content-Security-Policy "{CONTENT_POLICY}"\n'
            '        Strict-Transport-Security "max-age=31536000"\n        X-Content-Type-Options nosniff\n        Referrer-Policy no-referrer\n'
            '        Permissions-Policy "camera=(), microphone=(), geolocation=()"\n        -Server\n    }\n'
            '    @write not method GET HEAD\n    respond @write 405\n    root * /srv/app\n    file_server\n}\n')


def run(command, timeout=600):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:  # a hung test run counts as a failure, so rollback still happens
        return 124, f'timed out after {timeout} s: ' + (error.stdout.decode(errors='replace') if isinstance(error.stdout, bytes) else error.stdout or '')[-2000:]
    return result.returncode, (result.stdout + result.stderr)[-4000:]


def pytest_command(base_url):
    return ['python', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--browser', 'chromium', '--base-url', base_url, '/tests']


class DockerRemote:
    """Production effects: Docker on the rig, rsync to azure-vm through the restricted key."""
    ssh = 'ssh -i /key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR'

    def stage(self, src, tests):
        tag = uuid.uuid4().hex[:8]
        network, server = f'gflo-stage-{tag}', f'gflo-stage-{tag}-web'
        with tempfile.TemporaryDirectory() as scratch:
            caddyfile = Path(scratch) / 'Caddyfile'
            caddyfile.write_text(stage_caddyfile())
            try:
                run(['docker', 'network', 'create', '--internal', network])
                code, out = run(['docker', 'run', '-d', '--name', server, '--network', network, '--network-alias', 'stage',
                                 '-v', f'{caddyfile}:/etc/caddy/Caddyfile:ro', '-v', f'{Path(src).resolve()}:/srv/app:ro', CADDY_IMAGE])
                if code:
                    return False, out
                return self.e2e(tests, 'http://stage:8080', ['--network', network])
            finally:
                run(['docker', 'rm', '-f', server])
                run(['docker', 'network', 'rm', network])

    def e2e(self, tests, base_url, extra=()):
        name = f'gflo-e2e-{uuid.uuid4().hex[:8]}'
        try:  # a timeout kills only the docker client; the container itself must go too
            code, out = run(['docker', 'run', '--rm', '--name', name, '--ipc=host', *extra, '-v', f'{Path(tests).resolve()}:/tests:ro', '-w', '/tmp',
                             E2E_IMAGE, *pytest_command(base_url)], timeout=900)
        finally:
            run(['docker', 'rm', '-f', name])
        return code == 0, out

    def rsync(self, *args, mounts=()):
        volumes = [f'-v{KEY}:/key:ro'] + [f'-v{host}:{inside}:ro' for host, inside in mounts]
        return run(['docker', 'run', '--rm', *volumes, RSYNC_IMAGE, 'rsync', '-e', self.ssh, *args])

    def read_current(self, host):
        code, out = self.rsync('--list-only', '-l', f'{SERVER}:/{host}/current')
        found = re.search(r'current -> releases/([A-Za-z0-9._-]+)', out)
        if code == 0 and found:
            return found.group(1)
        if 'No such file' in out:
            return None
        raise ShipError(f'cannot read the live release of {host}: {out[-500:]}')

    def upload(self, host, release, src):
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / host / 'releases' / release
            shutil.copytree(src, target)
            # Only HOST/ is synced (never the app root itself), world-readable: apps-web serves as an unprivileged user.
            code, out = self.rsync('-r', '-p', '--chmod=D755,F644', f'/up/{host}/', f'{SERVER}:/{host}/', mounts=[(scratch, '/up')])
        if code:
            raise ShipError(f'upload failed: {out[-500:]}')

    def switch(self, host, release):
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / host).mkdir()
            if release:
                (Path(scratch) / host / 'current').symlink_to(f'releases/{release}')
                code, out = self.rsync('-l', f'/up/{host}/current', f'{SERVER}:/{host}/', mounts=[(scratch, '/up')])
            else:  # take the app offline: remove only the link
                code, out = self.rsync('-r', '--delete', '--include=/current', '--exclude=*', f'/up/{host}/', f'{SERVER}:/{host}/',
                                       mounts=[(scratch, '/up')])
        if code:
            raise ShipError(f'switching {host} to {release} failed: {out[-500:]}')

    def list_releases(self, host):
        code, out = self.rsync('--list-only', f'{SERVER}:/{host}/releases/')
        if code:
            raise ShipError(f'cannot list releases of {host}: {out[-500:]}')
        return [r for r in re.findall(r'^d\S+\s+\S+\s+\S+\s+\S+\s+([A-Za-z0-9._-]+)$', out, re.M) if r != '.']

    def prune(self, host, stale):
        """Delete STALE releases: an empty source with --delete, every other release protected."""
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / 'empty').mkdir()
            keep = [f'--filter=P /{r}/' for r in self.list_releases(host) if r not in stale]
            code, out = self.rsync('-r', '--delete', *keep, '/up/empty/', f'{SERVER}:/{host}/releases/', mounts=[(scratch, '/up')])
        if code:
            raise ShipError(f'pruning {host} failed: {out[-500:]}')

    def smoke(self, host, tries=30):
        """The index answers 200 over HTTPS; the first request of a new name waits for its certificate."""
        for _ in range(tries):
            code, _ = run(['docker', 'run', '--rm', RSYNC_IMAGE, 'sh', '-c', f'wget -q -O /dev/null https://{host}/'], timeout=60)
            if code == 0:
                return True
            time.sleep(3)
        return False

    def public(self, host, tests):
        self.smoke(host)
        return self.e2e(tests, f'https://{host}/')


def stale_releases(releases, live, previous, keep=KEEP):
    """Releases to delete: all but the newest KEEP (ids sort by time), never the live or the previous one."""
    newest = sorted(releases)[-keep:]
    return [r for r in sorted(releases) if r not in newest and r not in (live, previous)]


def ship(name, src, tests, remote, log=None, stage_only=False, release=None, keep=KEEP):
    log = log or LOG
    host = f'{name}.{DOMAIN}'
    entry = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), 'app': name, 'host': host}

    def record(status, **values):
        entry.update(values, status=status)
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        with open(log, 'a') as stream:
            stream.write(json.dumps(entry) + '\n')
        return entry

    files = validate(name, src)
    entry['files'] = len(files)
    ok, out = remote.stage(src, tests)
    if not ok:
        record('stage_failed', output=out[-1500:])
        raise ShipError('end-to-end tests failed on staging:\n' + out[-3000:])
    if stage_only:
        return record('staged')
    release = release or datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    previous = remote.read_current(host)
    entry.update(release=release, previous=previous)
    try:
        remote.upload(host, release, src)
        remote.switch(host, release)
    except ShipError as error:  # nothing switched, or the switch itself failed: the live release is unchanged
        record('deploy_failed', output=str(error)[-1500:])
        raise
    ok, out = remote.public(host, tests)
    if ok:
        try:
            stale = stale_releases(remote.list_releases(host), release, previous, keep)
            if stale:
                remote.prune(host, stale)
            entry['pruned'] = stale
        except ShipError as error:  # the release is live; old releases only cost disk
            entry['prune_error'] = str(error)[-500:]
        return record('live', url=f'https://{host}/')
    try:
        remote.switch(host, previous)
    except ShipError as error:
        record('rollback_failed', output=(out[-800:] + '\n' + str(error))[-1500:])
        raise ShipError(f'ROLLBACK FAILED for https://{host}/: release {release} may still be live: {error}') from error
    healthy = remote.smoke(host) if previous else None  # the old release answers; the new tests may not fit it
    record('rolled_back', output=out[-1500:], previous_healthy=healthy)
    raise ShipError(f'end-to-end tests failed on https://{host}/; rolled back to {previous or "offline"}:\n' + out[-3000:])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name')
    parser.add_argument('src')
    parser.add_argument('tests')
    parser.add_argument('--stage-only', action='store_true')
    args = parser.parse_args()
    try:
        print(json.dumps(ship(args.name, Path(args.src), Path(args.tests), DockerRemote(), stage_only=args.stage_only), indent=1))
    except ShipError as error:
        print(f'ship: {error}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
