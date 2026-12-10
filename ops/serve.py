#!/usr/bin/env python3
"""Serve every downloaded registry model behind one endpoint on the rig: llama.cpp router mode (gflo-router).

  serve.py up        write the preset from ops/models/registry.json and (re)start the router
  serve.py reload    rewrite the preset and restart the existing router container in place (registry args changed)
  serve.py down      stop and remove the router container
  serve.py status    container state, served models and their load state, registry models whose files are missing
  serve.py verify [NAME...]  hash model files against the registry SHA256 (after a download; reads every byte)

Clients pick a model with the request's "model" field (a registry name). The router keeps one model in VRAM
(--models-max 1) and swaps on demand: about 6 s plus the request with DirectIO and the persistent CUDA kernel cache
(.scratch/.sflo/18-mm-serving/run.md). Endpoint: http://127.0.0.1:18000, key in ~/.local/state/gflo-router/api-key.
Model files live under ~/llm-models (GFLO_MODELS overrides), mounted read-only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import urllib.request

REGISTRY = Path(__file__).resolve().parent / 'models' / 'registry.json'
ROOT = Path(os.environ.get('GFLO_MODELS', Path.home() / 'llm-models'))
STATE = Path.home() / '.local/state/gflo-router'
NAME = 'gflo-router'
OWNER = 'gflo.owner=router'
PORT = 18000
MOUNT = '/models'
TEMPLATES = Path(__file__).resolve().parent / 'models' / 'templates'  # chat-template overrides, mounted read-only
TEMPLATE_MOUNT = '/templates'
# Set by the router itself or by this script; a preset must not override them.
RESERVED = {'host', 'port', 'api-key', 'api-key-file', 'model', 'm', 'alias', 'a', 'hf-repo', 'hf', 'models-preset',
            'models-dir', 'models-max'}
NAME_PATTERN = re.compile(r'^[a-z0-9][a-z0-9.-]*$')


def ini_value(value):
    text = str(value).lower() if isinstance(value, bool) else str(value)
    if any(ch in text for ch in '\r\n[]') or text != text.strip():
        raise ValueError(f'preset value not allowed: {text!r}')
    return text


def ini_key(key):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', key) or key in RESERVED:
        raise ValueError(f'preset key not allowed: {key!r}')
    return key


def render_preset(registry, root):
    """The router's INI preset for the models whose files are all present under ROOT, and the missing files of the rest."""
    lines = ['version = 1', '', '[*]']
    lines += [f'{ini_key(k)} = {ini_value(v)}' for k, v in registry.get('defaults', {}).items()]
    missing = {}
    for name, model in registry['models'].items():
        if not NAME_PATTERN.fullmatch(name):
            raise ValueError(f'model name not allowed: {name!r}')
        args = [f'{ini_key(k)} = {ini_value(v)}' for k, v in model.get('args', {}).items()]
        merged = {**registry.get('defaults', {}), **model.get('args', {})}
        if str(merged.get('fit')).lower() in ('on', 'true', '1') and merged.get('n-gpu-layers', 'auto') != 'auto':
            # llama.cpp fits only options nobody set; with a layer count it gives up and the model spills out of VRAM.
            raise ValueError(f'{name}: fit needs n-gpu-layers = auto')
        files = model['files']
        if not files or any(Path(f).is_absolute() or '..' in Path(f).parts for f in files):
            raise ValueError(f'{name}: files must be paths relative to the model root')
        sizes = model.get('sizes') or [None] * len(files)
        if len(sizes) != len(files):
            raise ValueError(f'{name}: sizes must match files')
        # A file whose size differs from the recorded one is still downloading (or wrong): not served.
        absent = [f for f, size in zip(files, sizes) if not (Path(root) / f).is_file()
                  or size is not None and (Path(root) / f).stat().st_size != size]
        if absent:
            missing[name] = absent
            continue
        template = model.get('chat_template')
        if template is not None:
            if Path(template).name != template or not (TEMPLATES / template).is_file():
                raise ValueError(f'{name}: chat_template must name a file in {TEMPLATES}')
            args.append(f'chat-template-file = {ini_value(TEMPLATE_MOUNT + "/" + template)}')
        lines += ['', f'[{name}]', f'model = {ini_value(MOUNT + "/" + files[0])}', *args]
    return '\n'.join(lines) + '\n', missing


def verify_files(model, root):
    """Each file of a registry model: ok, mismatch (against its recorded SHA256) or missing. Reads every byte."""
    found = {}
    for name, digest in zip(model["files"], model["sha256"]):
        path = Path(root) / name
        if not path.is_file():
            found[name] = "missing"
            continue
        sha = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 24), b""):
                sha.update(block)
        found[name] = "ok" if sha.hexdigest() == digest else "mismatch"
    return found


def docker_args(registry, root, state):
    return ['run', '-d', '--pull', 'never', '--name', NAME, '--label', OWNER, '--restart', 'unless-stopped',
            '--gpus', 'all', '-p', f'127.0.0.1:{PORT}:8080',
            '-v', f'{root}:{MOUNT}:ro', '-v', f'{TEMPLATES}:{TEMPLATE_MOUNT}:ro', '-v', f'{state}/models.ini:/run/models.ini:ro',
            '-v', f'{state}/api-key:/run/api-key:ro', '-v', f'{state}/nvcache:/root/.nv', '-e', 'CUDA_CACHE_MAXSIZE=4294967296',
            registry['image'], '--models-preset', '/run/models.ini', '--models-max', '1',
            '--host', '0.0.0.0', '--port', '8080', '--api-key-file', '/run/api-key']


def docker(*args, check=True):
    return subprocess.run(['docker', *args], check=check, capture_output=True, text=True)


def inspect():
    found = docker('inspect', NAME, check=False)
    return json.loads(found.stdout)[0] if found.returncode == 0 else None


def remove_owned():
    current = inspect()
    if current:
        if current['Config'].get('Labels', {}).get('gflo.owner') != 'router':
            raise RuntimeError(f'container {NAME} belongs to another owner')
        docker('rm', '-f', NAME)


def get(path):
    request = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}',
                                     headers={'Authorization': 'Bearer ' + (STATE / 'api-key').read_text().strip()})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
        return json.load(response)


def up():
    registry = json.loads(REGISTRY.read_text())
    text, missing = render_preset(registry, ROOT)
    for other in ('gflo-model', 'local-vllm'):
        found = docker('inspect', '-f', '{{.State.Running}}', other, check=False)
        if found.stdout.strip() == 'true':
            raise RuntimeError(f'{other} is running and holds the GPU; stop it first (docker stop {other})')
    docker('image', 'inspect', registry['image'])
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / 'nvcache').mkdir(exist_ok=True)
    key = STATE / 'api-key'
    if not key.exists():
        key.touch(mode=0o600)
        key.write_text(secrets.token_urlsafe(32) + '\n')
    key.chmod(0o600)
    (STATE / 'models.ini').write_text(text)
    remove_owned()
    docker(*docker_args(registry, ROOT, STATE))
    wait_healthy()
    status(missing)


def reload():
    """Serve changed registry arguments without replacing the container. The preset is rewritten in place (the bind mount
    follows the file). A change of image or mounts needs `up`."""
    registry = json.loads(REGISTRY.read_text())
    text, missing = render_preset(registry, ROOT)
    current = inspect()
    if not current or current['Config'].get('Labels', {}).get('gflo.owner') != 'router':
        raise RuntimeError(f'no {NAME} container of ours to reload')
    if registry['image'] != current['Image']:
        raise RuntimeError('the router runs another image than the registry names: use `up`')
    (STATE / 'models.ini').write_text(text)
    docker('restart', NAME)
    wait_healthy()
    status(missing)


def wait_healthy():
    for _ in range(60):
        try:
            get('/health')
            break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError(f'router did not become healthy: docker logs {NAME}')


def status(missing=None):
    if missing is None:
        missing = render_preset(json.loads(REGISTRY.read_text()), ROOT)[1]
    current = inspect()
    running = bool(current and current['State']['Running'])
    models = None
    if running:
        models = {m['id']: m.get('status', {}).get('value') for m in get('/v1/models')['data']}
    print(json.dumps({'running': running, 'endpoint': f'http://127.0.0.1:{PORT}', 'models': models,
                      'missing_files': missing}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['up', 'reload', 'down', 'status', 'verify'])
    parser.add_argument('models', nargs='*', help='verify: registry names (default: all with files present)')
    parsed = parser.parse_args()
    action = parsed.action
    if action == 'verify':
        registry = json.loads(REGISTRY.read_text())
        missing = render_preset(registry, ROOT)[1]
        names = parsed.models or [n for n in registry['models'] if n not in missing]
        unknown = [n for n in names if n not in registry['models']]
        if unknown:
            parser.error('not in the registry: ' + ', '.join(unknown))
        print(json.dumps({n: verify_files(registry['models'][n], ROOT) for n in names}, indent=2))
        return
    if action == 'up':
        up()
    elif action == 'reload':
        reload()
    elif action == 'down':
        remove_owned()
    else:
        status()


if __name__ == '__main__':
    main()
