#!/usr/bin/env python3
"""Install and run the image service on the rig (unit 28d, decision 019).

  launch.py build      build the image (copies ops/image and the lease from the committed tree) -> gflo-image:<sha>
  launch.py fetch      download the model files into ~/llm-models/image (about 100 GB for every model in presets.json; HF_TOKEN not needed, repositories are public)
  launch.py up         (re)start the container `gflo-image` on the mesh address
  launch.py down | status | logs

Needs ~/.local/state/gflo-image/immich.env (mode 600, owner-made, never in a repository):
  IMMICH_URL=https://immich.ts.vpn.lmgx.site
  IMMICH_API_KEY=...        an Immich API key with asset.upload, album.create, album.read, albumAsset.create
  IMMICH_ALBUM=Generated    optional; created on the first photo when missing
The container runs as the rig user with the host's pid and network namespaces: the GPU lease tracks waiters by pid, and
its hook reaches the router on 127.0.0.1. It listens on the mesh address only (IMAGE_BIND), every capability dropped.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NAME = 'gflo-image'
STATE = Path.home() / '.local/state/gflo-image'
MODELS = Path.home() / 'llm-models/image'
LEASE_DIR = Path.home() / '.local/state/gpu-lease'
ROUTER_KEY = Path.home() / '.local/state/gflo-router/api-key'
MESH_IP, PORT = '100.64.0.5', 18200
KEYS = {'IMMICH_URL', 'IMMICH_API_KEY', 'IMMICH_ALBUM'}


def sh(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def sha():
    """The commit of this tree: git when it is a checkout, else the snapshot directory's name (install.sh)."""
    if (ROOT / '.git').exists():
        return subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    return ROOT.name


def tag():
    found = subprocess.run(['docker', 'images', '--format', '{{.Tag}}', 'gflo-image'], capture_output=True, text=True).stdout.split()
    found = [t for t in found if re.fullmatch(r'[0-9a-f]{7,}', t)]
    if not found:
        sys.exit('no gflo-image built yet: launch.py build')
    return found[0]  # docker lists newest first


def build():
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp)
        (context / 'gpu').mkdir()
        for name in ('service.py', 'generator.py', 'index.html', 'presets.json', 'Dockerfile'):
            (context / name).write_bytes((HERE / name).read_bytes())
        for name in ('lease.py', 'router_unload.py'):
            (context / 'gpu' / name).write_bytes((HERE.parent / 'gpu' / name).read_bytes())
        sh('docker', 'build', '-t', f'{NAME}:{sha()}', str(context))
    print(f'built {NAME}:{sha()}')


def presets():
    return json.loads((HERE / 'presets.json').read_text())


def fetch():
    """Every model in presets.json `models` plus the Real-ESRGAN weights, into ~/llm-models/image (public repositories, no token)."""
    target = MODELS
    for spec in presets()['models'].values():
        (target / spec['dir']).mkdir(parents=True, exist_ok=True)
    code = (
        'import json, sys\nfrom huggingface_hub import snapshot_download\n'
        'for m in json.loads(sys.argv[1]).values():\n'
        '    if m["family"] == "qwen21":\n'
        '        snapshot_download(m["repo"], allow_patterns=[m["gguf_file"], m["turbo_lora_file"], "SHA256SUMS", "LICENSE"], local_dir="/models/" + m["dir"])\n'
        '        snapshot_download(m["base_repo"], allow_patterns=m["base_patterns"] + ["LICENSE"], local_dir="/models/" + m["base"])\n'
        '    else:\n'
        '        snapshot_download(m["repo"], allow_patterns=m["patterns"], local_dir="/models/" + m["dir"])\n'
        'u = json.loads(sys.argv[2])\nsnapshot_download(u["repo"], allow_patterns=[u["file"], "README.md"], local_dir="/models/realesrgan")\n'
        's = u["seedvr2"]\nsnapshot_download(s["repo"], allow_patterns=[s["vae"]] + [e["dit"] for e in u["engines"].values() if "dit" in e], local_dir="/models/" + s["dir"])\n'
        'for k, l in json.loads(sys.argv[3]).items():\n'
        '    snapshot_download(l["repo"], allow_patterns=[l["file"]], local_dir="/models/loras/" + k)\n')
    sh('docker', 'run', '--rm', '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'HF_HUB_OFFLINE=0', '-e', 'HF_HOME=/tmp/hf',
       '-v', f'{target}:/models', f'{NAME}:{tag()}', 'python', '-c', code, json.dumps(presets()['models']), json.dumps(presets()['upscale']),
       json.dumps(presets().get('loras', {})))
    verify()


def verify():
    """The Qwen GGUF and LoRA match the repository's SHA256SUMS, the Real-ESRGAN weights their pinned sha256, every other model has its pipeline files."""
    for name, spec in presets()['models'].items():
        if spec.get('transformer_file'):
            if not (MODELS / spec['dir'] / spec['transformer_file']).exists():
                sys.exit(f'{name}: {spec["transformer_file"]} is missing: launch.py fetch')
            got = subprocess.run(['sha256sum', str(MODELS / spec['dir'] / spec['transformer_file'])], capture_output=True, text=True, check=True).stdout.split()[0]
            if got != spec['sha256']:
                sys.exit(f'{name}: sha256 {got} differs from the pinned {spec["sha256"]}')
            continue
        if spec['family'] != 'qwen21':
            for needed in ('model_index.json', 'transformer', 'text_encoder', 'vae'):
                if not (MODELS / spec['dir'] / needed).exists():
                    sys.exit(f'{name}: {MODELS / spec["dir"] / needed} is missing: launch.py fetch')
            continue
        folder = MODELS / spec['dir']
        sums = dict(line.split()[::-1] for line in (folder / 'SHA256SUMS').read_text().splitlines() if line.strip())
        for file in (spec['gguf_file'], spec['turbo_lora_file']):
            if file not in sums:
                sys.exit(f'{file} is not in SHA256SUMS')
            got = subprocess.run(['sha256sum', str(folder / file)], capture_output=True, text=True, check=True).stdout.split()[0]
            if got != sums[file]:
                sys.exit(f'{file}: sha256 {got} differs from SHA256SUMS {sums[file]}')
    up = presets()['upscale']
    got = subprocess.run(['sha256sum', str(MODELS / up['weights'])], capture_output=True, text=True, check=True).stdout.split()[0]
    if got != up['sha256']:
        sys.exit(f'{up["weights"]}: sha256 {got} differs from the pinned {up["sha256"]}')
    seed = up['seedvr2']
    pinned = [(f'{seed["dir"]}/{seed["vae"]}', seed['vae_sha256'])] + [(f'{seed["dir"]}/{e["dit"]}', e['sha256']) for e in up['engines'].values() if 'dit' in e]
    pinned += [(f'loras/{k}/{l["file"]}', l['sha256']) for k, l in presets().get('loras', {}).items() if l.get('sha256')]
    for name, want in pinned:
        got = subprocess.run(['sha256sum', str(MODELS / name)], capture_output=True, text=True, check=True).stdout.split()[0]
        if got != want:
            sys.exit(f'{name}: sha256 {got} differs from the pinned {want}')
    for k, l in presets().get('loras', {}).items():
        if not l.get('sha256'):
            print(f'warning: LoRA {k} has no pinned sha256 yet (file {MODELS / "loras" / k / l["file"]})')
    print('model files verified')


def settings():
    path = STATE / 'immich.env'
    if not path.is_file() or path.is_symlink():
        sys.exit(f'{path} is missing: IMMICH_URL, IMMICH_API_KEY (asset.upload, album.create, album.read, albumAsset.create), optional IMMICH_ALBUM')
    if path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid():
        sys.exit(f'{path} must be private to you (chmod 600)')
    keys = {line.partition('=')[0] for line in path.read_text().splitlines() if line.strip() and not line.startswith('#')}
    if not {'IMMICH_URL', 'IMMICH_API_KEY'} <= keys or keys - KEYS:
        sys.exit(f'{path} must define IMMICH_URL and IMMICH_API_KEY (and may define IMMICH_ALBUM), nothing else')
    return path


def up():
    env_file = settings()
    needed = [presets()['upscale']['weights']]
    needed += [f'loras/{k}/{l["file"]}' for k, l in presets().get('loras', {}).items()]
    seed = presets()['upscale']['seedvr2']
    needed += [f'{seed["dir"]}/{seed["vae"]}'] + [f'{seed["dir"]}/{e["dit"]}' for e in presets()['upscale']['engines'].values() if 'dit' in e]
    for spec in presets()['models'].values():
        if spec['family'] == 'qwen21':
            needed += [spec['dir'] + '/' + spec['gguf_file'], spec['base'] + '/model_index.json']
        elif spec.get('transformer_file'):
            needed += [spec['dir'] + '/' + spec['transformer_file']]
        else:
            needed += [spec['dir'] + '/model_index.json']
    for name in needed:
        if not (MODELS / name).exists():
            sys.exit(f'{MODELS / name} is missing: launch.py fetch')
    for path in (LEASE_DIR, STATE / 'data'):
        path.mkdir(parents=True, exist_ok=True)
    subprocess.run(['docker', 'rm', '-f', NAME], capture_output=True)
    sh('docker', 'run', '-d', '--name', NAME, '--restart', 'unless-stopped', '--gpus', 'all', '--network', 'host', '--pid', 'host',
       '--user', f'{os.getuid()}:{os.getgid()}', '--read-only', '--tmpfs', '/tmp:rw,nosuid,nodev,size=2g', '--cap-drop', 'ALL',
       '--security-opt', 'no-new-privileges', '--memory', '32g', '--memory-swap', '32g',
       '--env-file', str(env_file), '-e', f'IMAGE_BIND={MESH_IP}', '-e', f'IMAGE_PORT={PORT}', '-e', 'IMAGE_DATA=/data',
       '-e', 'GPU_LEASE_DIR=/lease', '-e', 'GPU_LEASE_CMD=python3 /opt/gpu/lease.py',
       '-e', 'GPU_LEASE_HOOK=python3 /opt/gpu/router_unload.py', '-e', 'GFLO_ROUTER_KEY_FILE=/run/router-key', '-e', 'HF_HOME=/tmp/hf', '-e', 'HOME=/tmp',
       '-v', '/etc/passwd:/etc/passwd:ro', '-v', '/etc/group:/etc/group:ro',  # the rig user's uid must resolve (torch, getpass)
       '-v', f'{MODELS}:/models:ro', '-v', f'{STATE / "data"}:/data', '-v', f'{LEASE_DIR}:/lease', '-v', f'{ROUTER_KEY}:/run/router-key:ro',
       f'{NAME}:{tag()}')
    print(f'{NAME} up on http://{MESH_IP}:{PORT}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['build', 'fetch', 'verify', 'up', 'down', 'status', 'logs'])
    action = parser.parse_args().action
    if action == 'down':
        sh('docker', 'rm', '-f', NAME)
    elif action == 'status':
        sh('docker', 'ps', '-a', '--filter', f'name={NAME}', '--format', '{{.Names}} {{.Image}} {{.Status}}')
    elif action == 'logs':
        sh('docker', 'logs', '--tail', '50', NAME)
    else:
        globals()[action]()


if __name__ == '__main__':
    main()
