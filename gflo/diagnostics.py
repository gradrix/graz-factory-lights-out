"""Owner-policy HTTP observations, never candidate acceptance or network authority.

Policy schema: {"version": 1, "targets": {"operation": {"url": "https://.../",
"status": 200, "contains": "marker", "phase": "https", "commit": "40 hex"}}}.
Only the trusted controller loads policy. Pass candidate_root and cache_dir there;
never mount these paths into generated-code containers. Pin policy_hash in the run
record and compare on resume. A target commit is an owner's declaration, not proof
of what a server executes. Diagnostic success must never promote a candidate.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ID = re.compile(r'[a-z][a-z0-9_-]{0,63}')
COMMIT = re.compile(r'[a-f0-9]{40}')
MAX_BODY = 65536
MAX_POLICY = 65536
CATEGORIES = {'DNS', 'TLS', 'connect', 'auth', 'status', 'body', 'timeout', 'unavailable'}


class PolicyError(ValueError):
    """An invalid or changed trusted policy; no network operation is authorized."""


def _absolute(path):
    path = Path(path)
    if not path.is_absolute():
        raise PolicyError('controller paths must be absolute')
    for component in (path, *path.parents):
        if component.is_symlink():
            raise PolicyError('controller paths must not contain symlinks')
    return path


def _outside(path, candidate_root):
    if candidate_root is not None and path.resolve().is_relative_to(Path(candidate_root).resolve()):
        raise PolicyError('controller data must stay outside the candidate')


def _private_read(path, limit=MAX_POLICY):
    path = _absolute(path)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise PolicyError('controller file must be a regular owner-owned mode600 file')
            raw = stream.read(limit + 1)
    except OSError:
        raise PolicyError('controller file unavailable') from None
    if len(raw) > limit:
        raise PolicyError('controller file too large')
    return raw


def _json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PolicyError('duplicate policy key')
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError):
        raise PolicyError('invalid controller JSON') from None


def _valid_commit(value):
    return isinstance(value, str) and COMMIT.fullmatch(value) is not None


def _spec(value):
    if not isinstance(value, dict) or set(value) != {'url', 'status', 'contains', 'phase', 'commit'}:
        raise PolicyError('target requires a frozen URL, status, marker, phase and commit')
    url = value['url']
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise PolicyError('invalid frozen target URL')
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None or \
                parts.password is not None or parts.query or parts.fragment or '\\' in url or port == 0:
            raise ValueError()
    except ValueError:
        raise PolicyError('target URL must be static HTTP(S), without credentials, query or fragment') from None
    if type(value['status']) is not int or not 200 <= value['status'] < 300 or \
            not isinstance(value['contains'], str) or not value['contains'].strip() or len(value['contains']) > 200 or \
            not isinstance(value['phase'], str) or not ID.fullmatch(value['phase']) or not _valid_commit(value['commit']):
        raise PolicyError('invalid target operation contract')
    return dict(value)


class Registry:
    @classmethod
    def from_file(cls, path, *, candidate_root=None, cache_dir=None):
        path = _absolute(path)
        _outside(path, candidate_root)
        raw = _private_read(path)
        data = _json(raw)
        if not isinstance(data, dict) or set(data) != {'version', 'targets'} or type(data['version']) is not int or \
                data['version'] != 1 or not isinstance(data['targets'], dict) or not 1 <= len(data['targets']) <= 32:
            raise PolicyError('invalid diagnostic policy version or targets')
        targets = {}
        for name, value in data['targets'].items():
            if not isinstance(name, str) or not ID.fullmatch(name):
                raise PolicyError('invalid diagnostic target ID')
            targets[name] = _spec(value)
        registry = cls()
        registry._path, registry._targets = path, targets
        registry.policy_hash = hashlib.sha256(raw).hexdigest()
        registry._memory = {}
        registry._cache = None
        if cache_dir is not None:
            cache_dir = _absolute(cache_dir)
            _outside(cache_dir, candidate_root)
            cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = cache_dir.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700 or not stat.S_ISDIR(info.st_mode):
                raise PolicyError('cache must be an owner-owned mode700 directory')
            registry._cache = cache_dir
        return registry

    @property
    def targets(self):
        """Only safe IDs and phase descriptions; never network coordinates."""
        return {name: {'description': value['phase'] + ' operation'} for name, value in self._targets.items()}

    def probe(self, target_id, *, timeout=10, candidate_commit=None):
        if not isinstance(target_id, str) or not ID.fullmatch(target_id) or target_id not in self._targets:
            raise PolicyError('unknown diagnostic target ID')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise PolicyError('timeout must be positive and finite')
        if hashlib.sha256(_private_read(self._path)).hexdigest() != self.policy_hash:
            raise PolicyError('diagnostic policy changed during the run')
        spec = self._targets[target_id]
        candidate_commit = candidate_commit if candidate_commit is not None else spec['commit']
        if not _valid_commit(candidate_commit):
            raise PolicyError('candidate cache identity must be a full commit')
        key = hashlib.sha256(f'{self.policy_hash}:{candidate_commit}:{target_id}'.encode()).hexdigest()
        if key in self._memory:
            return dict(self._memory[key])
        cache_file = self._cache / (key + '.json') if self._cache else None
        if cache_file and cache_file.exists():
            result = _json(_private_read(cache_file))
            if not self._receipt_valid(result, target_id, spec, candidate_commit):
                raise PolicyError('invalid diagnostic cache receipt')
        else:
            observation = _observe(spec, min(float(timeout), 10.0))
            result = {'target_id': target_id, 'phase': spec['phase'], 'declared_commit': spec['commit'],
                      'source': 'owner-policy', 'candidate_commit': candidate_commit,
                      'policy_hash': self.policy_hash, 'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                      **observation}
            if cache_file:
                descriptor, temporary = tempfile.mkstemp(prefix='.probe-', dir=self._cache)
                try:
                    with os.fdopen(descriptor, 'w') as stream:
                        json.dump(result, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, cache_file)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
        self._memory[key] = result
        return dict(result)

    def _receipt_valid(self, result, target_id, spec, candidate_commit):
        required = {'target_id', 'phase', 'declared_commit', 'source', 'candidate_commit', 'policy_hash',
                    'timestamp', 'observed_status', 'body_match', 'passed', 'error_category'}
        return isinstance(result, dict) and set(result) == required and \
            all(result[k] == v for k, v in {'target_id': target_id, 'phase': spec['phase'],
                'declared_commit': spec['commit'], 'source': 'owner-policy', 'candidate_commit': candidate_commit,
                'policy_hash': self.policy_hash}.items()) and \
            (not result['passed'] or result['observed_status'] == spec['status']) and \
            isinstance(result['timestamp'], str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', result['timestamp']) is not None and \
            _observation_valid({k: result[k] for k in ('observed_status', 'body_match', 'passed', 'error_category')})


def _observation_valid(result):
    if not isinstance(result, dict) or set(result) != {'observed_status', 'body_match', 'passed', 'error_category'}:
        return False
    return (result['observed_status'] is None or type(result['observed_status']) is int and 100 <= result['observed_status'] <= 599) and \
        type(result['body_match']) is bool and type(result['passed']) is bool and \
        (result['error_category'] is None or isinstance(result['error_category'], str) and result['error_category'] in CATEGORIES) and \
        (result['passed'] == (result['body_match'] and result['error_category'] is None and result['observed_status'] is not None))


def _failure(category, status=None):
    return {'observed_status': status, 'body_match': False, 'passed': False, 'error_category': category}


def _observe(spec, timeout):
    # A subprocess bounds DNS, TLS and slow response streams too: socket timeout
    # alone is per operation and cannot bound DNS or a peer dripping bytes.
    try:
        done = subprocess.run([sys.executable, '-I', str(Path(__file__).resolve()), str(timeout)],
                              input=json.dumps(spec), capture_output=True, text=True, timeout=timeout, env={})
        result = _json(done.stdout) if done.returncode == 0 else None
        return result if _observation_valid(result) else _failure('unavailable')
    except subprocess.TimeoutExpired:
        return _failure('timeout')
    except (OSError, ValueError):
        return _failure('unavailable')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http_probe(spec, timeout):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(urllib.request.Request(spec['url'], method='GET'), timeout=timeout) as response:
            status = response.status
            if status != spec['status']:
                return _failure('status', status)
            body = response.read(MAX_BODY + 1)
            matched = len(body) <= MAX_BODY and spec['contains'] in body.decode('utf-8', errors='replace')
            return {'observed_status': status, 'body_match': matched, 'passed': matched,
                    'error_category': None if matched else 'body'}
    except urllib.error.HTTPError as error:
        return _failure('auth' if error.code in (401, 403) else 'status', error.code)
    except (OSError, ValueError) as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        category = 'DNS' if isinstance(reason, socket.gaierror) else \
            'TLS' if isinstance(reason, ssl.SSLError) else \
            'timeout' if isinstance(reason, TimeoutError) else \
            'connect' if isinstance(reason, ConnectionError) else 'unavailable'
        return _failure(category)


if __name__ == '__main__':
    # Trusted controller child only; no generated executable or arbitrary args.
    print(json.dumps(_http_probe(_spec(_json(sys.stdin.read(MAX_POLICY + 1))), float(sys.argv[1]))))
