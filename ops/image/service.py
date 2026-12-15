#!/usr/bin/env python3
"""Image service (unit 28d, decision 019): a prompt in, a photo in an Immich album out, the GPU taken at top priority.

Runs in the `gflo-image` container on the rig (ops/image/launch.py); https://image.ts.vpn.lmgx.site reaches it over the
mesh only. One worker thread:

  queued -> waiting_gpu -> generating -> uploading -> done          (failed / upload_failed end a job)

`waiting_gpu`: an `interactive` lease of kind `media` (ops/gpu/lease.py). Interactive is the strictest class, so a
benchmark gives way at its next safe point and a factory run waits; the lease hook (ops/gpu/media_hook.py) waits until the
model server has left the GPU (ops/gpu/vllm_guard.py stops vLLM for it and starts it again afterwards). The lease is held while the queued images are made, the pipeline is unloaded, the lease is released,
then the photos are uploaded (an Immich outage never holds the GPU). A lease that cannot be renewed stops the job.

HTTP (all JSON except / and the image bytes):
  GET  /                      the page          GET /health            {"ok": true, ...}
  GET  /api/presets           presets and sizes GET /api/jobs          newest first (the last 50)
  POST /api/generate          {mode?, prompt, model?, preset?, size?, seed?, steps?, cfg?, negative?, upscale?, source?} -> 202 {id, ...};
                              mode generate (default), edit (prompt + source) or upscale (source); source is {"job": ID} or
                              {"upload": ID}; model is a key of presets.json `models`; upscale is {target} (long edge in px) and is also applied to a generate or edit result when present
  POST /api/upload            the image bytes (image/png, jpeg or webp, up to 25 MB) -> 201 {"upload": ID}
  GET  /api/jobs/ID           one job           GET /api/jobs/ID/image the PNG (kept for the last 50 jobs), /thumb a small JPEG
  POST /api/jobs/ID/retry     upload again after `upload_failed`
  DELETE /api/jobs/ID         a finished job: the photo goes to Immich's trash (key needs asset.delete), then the local copy and the entry

Only the mesh reaches it, and a browser on the mesh must not be steerable by another site: the Host header must be a
known name (DNS rebinding) and a POST must come from the page itself (Origin) as JSON.
Environment: IMAGE_BIND (default 100.64.0.5), IMAGE_PORT (18200), IMAGE_HOSTS (extra allowed Host names),
IMAGE_DATA (/data), IMAGE_PRESETS, IMMICH_URL, IMMICH_API_KEY, IMMICH_ALBUM (default "Generated"), GPU_LEASE_CMD
(default "python3 /opt/gpu/lease.py"), IMAGE_LEASE_WAIT_S (7200), IMAGE_LEASE_TTL_S (unset: the lease is held while this process lives, `--hold-pid`; set: renewed on that ttl).
"""
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PUBLIC_HOST = 'image.ts.vpn.lmgx.site'
MAX_PROMPT = 2000
MAX_PENDING = 20
MAX_LORAS = 3
KEEP = 50
LOST = 75  # gpu-lease exit code: the lease vanished
FINAL = ('done', 'failed', 'upload_failed', 'deleted')
DELETABLE = ('done', 'failed', 'upload_failed')
MODES = ('generate', 'edit', 'upscale')
MAX_UPLOAD = 25 * 1024 * 1024
KEEP_UPLOADS = 20
IMAGE_MAGIC = ((b'\x89PNG\r\n\x1a\n', 'png'), (b'\xff\xd8\xff', 'jpeg'), (b'RIFF', 'webp'))


class Refused(Exception):
    """A request that cannot be served; .code is the HTTP status."""

    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


class LeaseLost(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def image_kind(data):
    """'png', 'jpeg' or 'webp' by the file's first bytes; None for anything else."""
    for magic, kind in IMAGE_MAGIC:
        if data.startswith(magic) and (kind != 'webp' or data[8:12] == b'WEBP'):
            return kind
    return None


def png_text(png, items):
    """The PNG with one UTF-8 text chunk (iTXt) per item right after the header, so the prompt and settings travel with
    the file (Immich reads `Description` as the photo description; other tools show it as a comment)."""
    if not png.startswith(b'\x89PNG\r\n\x1a\n') or png[12:16] != b'IHDR':
        return png
    out = b''
    for key, value in items.items():
        body = key.encode('latin-1') + b'\0\0\0\0\0' + value.encode('utf-8')  # keyword, no compression, no language, no translation
        out += len(body).to_bytes(4, 'big') + b'iTXt' + body + zlib.crc32(b'iTXt' + body).to_bytes(4, 'big')
    end = 8 + 12 + int.from_bytes(png[8:12], 'big')  # signature + the IHDR chunk
    return png[:end] + out + png[end:]


def model_spec(presets, name=None):
    return presets['models'][name or presets['default_model']]


def settings_of(job, presets):
    """(model spec, preset dict, steps, cfg, negative) a job was made with; jobs written before the model registry fall back to the default model."""
    spec = model_spec(presets, job.get('model'))
    preset = spec['presets'].get(job.get('preset') or '', {})
    steps = job.get('steps') if job.get('steps') is not None else preset.get('steps')
    cfg = job.get('cfg') if job.get('cfg') is not None else preset.get('cfg')
    return spec, preset, steps, cfg, job.get('negative') if job.get('negative') is not None else spec.get('negative', '')


def describe(job, presets):
    """The description every photo carries: the prompt, then a line with the model and settings (and one with the upscale)."""
    mode = job.get('mode', 'generate')
    lines = []
    if mode != 'upscale':
        spec, preset, steps, cfg, negative = settings_of(job, presets)
        detail = f'{steps} steps, CFG {cfg}' + (', Turbo LoRA' if preset.get('turbo') else '')
        line = f'{"Edited with" if mode == "edit" else "Made with"} {spec["label"]} · {job.get("preset")} ({detail}) · ' \
               + (f'{job["size"]} · ' if mode == 'generate' else '') + f'seed {job["seed"]}'
        if job.get('loras'):
            line += ' · LoRA ' + ', '.join(f'{presets["loras"][l["id"]]["label"]} {l["scale"]:g}' for l in job['loras'] if l['id'] in presets.get('loras', {}))
        if negative.strip():
            line += f' · negative prompt: {negative.strip()}'
        lines.append(line)
    options = job.get('upscale') or ({'target': 3840} if mode == 'upscale' else None)
    if options:
        up = presets['upscale']
        engine = up['engines'].get(options.get('engine') or up['default_engine'], up['engines'][up['default_engine']])
        line = f'Upscaled to {options["target"]} px on the long edge with {engine["label"]}'
        lines.append(line)
    source = job.get('source')
    if source and 'job' in source:
        lines[-1] += f' · from result {source["job"]}'
    elif source:
        lines[-1] += ' · from an uploaded image'
    return (job['prompt'].strip() + '\n\n' if job.get('prompt') else '') + '\n'.join(lines)


def load_presets(path=None):
    data = json.loads(Path(path or os.environ.get('IMAGE_PRESETS') or HERE / 'presets.json').read_text())
    if data['default_model'] not in data['models']:
        raise ValueError('default_model is not listed')
    for name, spec in data['models'].items():
        if spec.get('family') not in ('qwen21', 'zimage', 'flux2klein') or not set(spec.get('modes', ())) <= {'generate', 'edit'} or not spec.get('modes'):
            raise ValueError(f'model {name}: a known family and modes (generate, edit) are required')
        if not (isinstance(spec.get('max_pixels'), int) and spec['max_pixels'] >= 262144 and spec.get('dir') and spec.get('label')):
            raise ValueError(f'model {name}: label, dir and max_pixels are required')
        if spec['default_preset'] not in spec['presets']:
            raise ValueError(f'model {name}: default preset is not listed')
        for pname, preset in spec['presets'].items():
            if not (isinstance(preset.get('steps'), int) and 1 <= preset['steps'] <= 100 and isinstance(preset.get('cfg'), (int, float))):
                raise ValueError(f'model {name} preset {pname}: steps (1-100) and cfg are required')
    for size in data['sizes']:
        if not re.fullmatch(r'\d{3,4}x\d{3,4}', size) or any(int(n) % 16 for n in size.split('x')):
            raise ValueError(f'size {size!r} is not WIDTHxHEIGHT in multiples of 16')
    up = data['upscale']
    if not (up.get('weights') and up.get('targets') and all(isinstance(t, int) and 512 <= t <= 16384 for t in up['targets']) and up.get('default_target') in up['targets']):
        raise ValueError('upscale: weights, targets (512-16384) and a default_target from them are required')
    if up.get('default_engine') not in up.get('engines', {}):
        raise ValueError('upscale: engines and a default_engine from them are required')
    for ename, engine in up['engines'].items():
        if not engine.get('label') or (ename != up['default_engine'] and not (engine.get('dit') and engine.get('sha256') and engine.get('max_target') in up['targets'])):
            raise ValueError(f'upscale engine {ename}: label, dit, sha256 and a max_target from the targets are required')
    for lname, lora in data.get('loras', {}).items():
        if not (lora.get('repo') and str(lora.get('file', '')).endswith('.safetensors') and lora.get('label') and lora.get('models')
                and set(lora['models']) <= set(data['models']) and isinstance(lora.get('scale'), (int, float)) and 0 < lora['scale'] <= 1.5):
            raise ValueError(f'LoRA {lname}: label, repo, a .safetensors file, known models and a scale are required')
    if data['default_size'] not in data['sizes']:
        raise ValueError('default size is not listed')
    return data


# ---------------------------------------------------------------- the GPU lease

class Lease:
    """The `gpu-lease` command (ops/gpu/lease.py): acquire waits for the turn, release gives it back. By default the lease
    is held while this service's process lives (--hold-pid: the container shares the host's process table), which every
    version of gpu-lease checks the same way; with a TTL a thread renews it instead."""

    def __init__(self, command, ttl=None, wait_s=7200, renew_every=None, popen=subprocess.Popen, run=subprocess.run, pid=None):
        self.command, self.ttl, self.wait_s = shlex.split(command), ttl, wait_s
        self.pid = pid or os.getpid()
        self.renew_every = renew_every or max((ttl or 0) / 4, 0.5)
        self.popen, self.run = popen, run
        self.id, self.lost, self._stop = None, False, threading.Event()

    def acquire(self, name):
        process = self.popen([*self.command, 'acquire', '--name', name, '--class', 'interactive', '--kind', 'media',
                              *(['--ttl', str(self.ttl)] if self.ttl else ['--hold-pid', str(self.pid)]),
                              '--wait-max', str(self.wait_s)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        out, err = process.communicate()
        if process.returncode != 0 or not out.strip():
            reason = (err or '').strip().splitlines()[-1:] or [f'exit {process.returncode}']
            raise LeaseLost(f'the GPU was not granted: {reason[0]}')
        self.id, self.lost = out.strip().splitlines()[-1], False
        self._stop.clear()
        if self.ttl:
            threading.Thread(target=self._renew, daemon=True).start()

    def _renew(self):
        while not self._stop.wait(self.renew_every):
            result = self.run([*self.command, 'renew', self.id], capture_output=True)
            if result.returncode != 0:
                self.lost = True
                return

    def release(self):
        self._stop.set()
        if self.id:
            self.run([*self.command, 'release', self.id], capture_output=True)
        self.id = None

    def check(self):
        if self.lost:
            raise LeaseLost('the GPU lease was lost while generating')


# ---------------------------------------------------------------- Immich

class Immich:
    """Upload a photo and put it in an album (Immich API, key needs asset.upload, album.create, album.read, albumAsset.create)."""

    def __init__(self, url, key, album, opener=urllib.request.urlopen):
        self.url, self.key, self.album, self.open = url.rstrip('/'), key, album, opener
        self._album_id = None

    def _call(self, method, path, body=None, content_type='application/json', timeout=120):
        data = body if isinstance(body, bytes) else (None if body is None else json.dumps(body).encode())
        request = urllib.request.Request(f'{self.url}/api{path}', data=data, method=method,
                                         headers={'x-api-key': self.key, 'Accept': 'application/json',
                                                  **({'Content-Type': content_type} if data is not None else {})})
        try:
            with self.open(request, timeout=timeout) as response:
                raw = response.read()
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as error:
            detail = error.read(300).decode('utf-8', 'replace')
            raise RuntimeError(f'Immich {method} {path} answered {error.code}: {detail}') from error
        except (urllib.error.URLError, OSError) as error:
            raise RuntimeError(f'Immich {method} {path} failed: {error}') from error

    def upload(self, filename, png, created):
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (('fileCreatedAt', created), ('fileModifiedAt', created)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="assetData"; filename="{filename}"\r\n'
                     f'Content-Type: image/png\r\n\r\n'.encode() + png + b'\r\n')
        parts.append(f'--{boundary}--\r\n'.encode())
        reply = self._call('POST', '/assets', b''.join(parts), f'multipart/form-data; boundary={boundary}', timeout=300)
        return reply['id']

    def album_id(self):
        if self._album_id:
            return self._album_id
        for album in self._call('GET', '/albums'):
            if album.get('albumName') == self.album:
                self._album_id = album['id']
                return self._album_id
        return None

    def add_to_album(self, asset_id):
        album = self.album_id()
        if album is None:
            self._album_id = self._call('POST', '/albums', {'albumName': self.album, 'assetIds': [asset_id]})['id']
            return self._album_id
        for result in self._call('PUT', f'/albums/{album}/assets', {'ids': [asset_id]}):
            if result.get('success') is False and result.get('error') != 'duplicate':
                raise RuntimeError(f'Immich did not add the photo to the album: {result.get("error")}')
        return album

    def set_description(self, asset_id, text):
        """The photo's description in Immich (needs asset.update; the PNG carries the same text as a fallback)."""
        self._call('PUT', f'/assets/{asset_id}', {'description': text})

    def publish(self, filename, png, created, description=None):
        """(asset id, album id, warning). An asset that was uploaded stays; a retry after a failed album step finds it as a
        duplicate. A refused description is a warning, not a failure: the photo is in the album with the text in its file."""
        asset = self.upload(filename, png, created)
        warning = None
        if description:
            try:
                self.set_description(asset, description)
            except RuntimeError as error:
                warning = f'the photo is in Immich but its description could not be set through the API: {error}'
        return asset, self.add_to_album(asset), warning

    def delete_asset(self, asset_id):
        """Move the photo to Immich's trash (recoverable there; not forced). Needs the asset.delete permission."""
        self._call('DELETE', '/assets', {'ids': [asset_id], 'force': False})

    def asset_link(self, asset_id):
        return f'{self.url}/photos/{asset_id}'


# ---------------------------------------------------------------- the service

class Service:
    def __init__(self, data_dir, presets, lease, immich, generator, pending_limit=MAX_PENDING):
        self.data, self.presets, self.lease, self.immich, self.generator = Path(data_dir), presets, lease, immich, generator
        self.out, self.src, self.uploads = self.data / 'out', self.data / 'src', self.data / 'uploads'
        for folder in (self.out, self.src, self.uploads):
            folder.mkdir(parents=True, exist_ok=True)
        self.log_file = self.data / 'jobs.jsonl'
        self.limit = pending_limit
        self.jobs, self.lock, self.queue = {}, threading.RLock(), queue.Queue()
        self.stopped = threading.Event()
        self._recover()

    # persistence: every state change is one line; the last line of a job wins
    def _save(self, job):
        with self.lock:
            with open(self.log_file, 'a') as log:
                log.write(json.dumps(job) + '\n')

    def _recover(self):
        if self.log_file.exists():
            for line in self.log_file.read_text().splitlines():
                try:
                    job = json.loads(line)
                    self.jobs[job['id']] = job
                except (ValueError, KeyError):
                    continue
        for job in self.jobs.values():
            if job['state'] in FINAL:
                continue
            if job['state'] == 'uploading' and (self.out / f'{job["id"]}.png').exists():
                job.update(state='upload_failed', error='the service restarted during the upload; retry it')
            else:
                job.update(state='failed', error='the service restarted before the image was made')
            self._save(job)

    def update(self, job, **fields):
        with self.lock:
            job.update(fields, updated=now())
            self._save(job)

    # --- requests
    def store_upload(self, data):
        """Keep an image the page uploaded as the source of an edit or an upscale; returns its id."""
        if not 0 < len(data) <= MAX_UPLOAD:
            raise Refused(f'the image must be 1 byte to {MAX_UPLOAD // 2 ** 20} MB', 413)
        if image_kind(data) is None:
            raise Refused('the file is not a PNG, JPEG or WebP image', 415)
        upload_id = uuid.uuid4().hex[:12]
        (self.uploads / f'{upload_id}.img').write_bytes(data)
        for old in sorted(self.uploads.glob('*.img'), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_UPLOADS:]:
            old.unlink(missing_ok=True)
        return {'upload': upload_id}

    def _source(self, ref):
        """(bytes, the source reference, the source's prompt) for a finished result or an uploaded image."""
        if not isinstance(ref, dict) or len(ref) != 1 or not isinstance(next(iter(ref.values())), str):
            raise Refused('a source is needed: {"job": ID} or {"upload": ID}')
        (kind, key), = ref.items()
        if kind == 'job':
            if not re.fullmatch(r'[0-9a-f]{12}', key):
                raise Refused('unknown source result', 404)
            data, prompt = self.image_path(key).read_bytes(), self.job(key).get('prompt', '')
        elif kind == 'upload' and re.fullmatch(r'[0-9a-f]{12}', key) and (self.uploads / f'{key}.img').is_file():
            data, prompt = (self.uploads / f'{key}.img').read_bytes(), ''
        else:
            raise Refused('unknown source image', 404)
        return data, {kind: key}, prompt

    def _upscale_options(self, raw, required):
        """{'target': long edge in px}, or None when the job is not upscaled."""
        up = self.presets['upscale']
        if not raw and not required:
            return None
        raw = raw if isinstance(raw, dict) else {}
        target, engine = raw.get('target', up['default_target']), raw.get('engine', up['default_engine'])
        if target not in up['targets']:
            raise Refused(f'the upscale size must be one of {up["targets"]}')
        if not isinstance(engine, str) or engine not in up['engines']:
            raise Refused(f'the upscale engine must be one of {list(up["engines"])}')
        if target > up['engines'][engine].get('max_target', max(up['targets'])):
            raise Refused(f'{up["engines"][engine]["label"]} upscales to at most {up["engines"][engine]["max_target"]} px; pick a smaller size or Real-ESRGAN')
        return {'target': target, 'engine': engine}

    def _loras(self, raw, name):
        """[{'id', 'scale'}] for the community LoRAs asked for on model `name` (none when absent)."""
        known = self.presets.get('loras', {})
        if raw in (None, ''):
            return []
        if not isinstance(raw, list) or len(raw) > MAX_LORAS:
            raise Refused(f'loras must be a list of at most {MAX_LORAS} entries')
        chosen = []
        for item in raw:
            item = item if isinstance(item, dict) else {}
            lora = known.get(item.get('id'))
            if lora is None or name not in lora['models']:
                raise Refused(f'LoRA {item.get("id")!r} is unknown or does not fit this model')
            scale = item.get('scale', lora['scale'])
            if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0 < scale <= 1.5:
                raise Refused('a LoRA weight must be a number above 0 and at most 1.5')
            if any(c['id'] == item['id'] for c in chosen):
                raise Refused(f'LoRA {item["id"]!r} is listed twice')
            chosen.append({'id': item['id'], 'scale': float(scale)})
        return chosen

    def submit(self, body):
        mode = body.get('mode') or 'generate'
        if mode not in MODES:
            raise Refused(f'unknown mode {mode!r}')
        source, source_data, prompt = None, None, (body.get('prompt') if mode != 'upscale' else '')
        if mode != 'upscale':
            if not isinstance(prompt, str) or not prompt.strip():
                raise Refused('a prompt is required' if mode == 'generate' else 'describe the change you want')
            if len(prompt) > MAX_PROMPT:
                raise Refused(f'the prompt is longer than {MAX_PROMPT} characters')
        if mode != 'generate':
            source_data, source, source_prompt = self._source(body.get('source'))
            if mode == 'upscale':
                prompt = source_prompt  # the photo keeps the prompt it was made from
        fields = {'model': None, 'preset': None, 'size': None, 'steps': None, 'cfg': None, 'negative': None}
        if mode != 'upscale':
            name = body.get('model') or self.presets['default_model']
            spec = self.presets['models'].get(name)
            if spec is None:
                raise Refused(f'unknown model {name!r}')
            if mode not in spec['modes']:
                raise Refused(f'{spec["label"]} cannot do "{mode}"')
            preset = body.get('preset') or spec['default_preset']
            if preset not in spec['presets']:
                raise Refused(f'unknown preset {preset!r} for {spec["label"]}')
            size = (body.get('size') or self.presets['default_size']) if mode == 'generate' else None
            if size is not None:
                if size not in self.presets['sizes']:
                    raise Refused(f'unknown size {size!r}')
                width, height = (int(n) for n in size.split('x'))
                if width * height > spec['max_pixels']:
                    raise Refused(f'{spec["label"]} makes at most {spec["max_pixels"] / 1e6:.1f} megapixels; pick a smaller size (upscale afterwards)')
            steps, cfg, negative = body.get('steps'), body.get('cfg'), body.get('negative')
            if steps in (None, ''):
                steps = spec['presets'][preset]['steps']
            elif type(steps) is not int or not 1 <= steps <= 100:
                raise Refused('steps must be a whole number from 1 to 100')
            if cfg in (None, ''):
                cfg = spec['presets'][preset]['cfg']
            elif isinstance(cfg, bool) or not isinstance(cfg, (int, float)) or not 0 <= cfg <= 20:
                raise Refused('CFG must be a number from 0 to 20')
            if negative in (None, ''):
                negative = spec.get('negative', '')
            elif not isinstance(negative, str) or len(negative) > 1000:
                raise Refused('the negative prompt must be text of at most 1000 characters')
            fields = {'model': name, 'preset': preset, 'size': size, 'steps': steps, 'cfg': float(cfg), 'negative': negative,
                      'loras': self._loras(body.get('loras'), name)}
        upscale = self._upscale_options(body.get('upscale'), required=mode == 'upscale')
        seed = body.get('seed') if mode != 'upscale' else 0
        if seed in (None, ''):
            seed = int.from_bytes(os.urandom(4), 'big')
        elif type(seed) is not int or not 0 <= seed < 2 ** 32:
            raise Refused('the seed must be a whole number from 0 to 4294967295')
        with self.lock:
            if sum(1 for j in self.jobs.values() if j['state'] not in FINAL) >= self.limit:
                raise Refused('too many images are waiting; try again when some are done', 429)
            job = {'id': uuid.uuid4().hex[:12], 'state': 'queued', 'mode': mode, 'prompt': (prompt or '').strip(), **fields,
                   'upscale': upscale, 'seed': seed, 'created': now(), 'updated': now()}
            if source:
                job['source'] = source
                (self.src / f'{job["id"]}.img').write_bytes(source_data)  # the job keeps its own copy: deleting the source is fine
            self.jobs[job['id']] = job
            self._save(job)
        self.queue.put(job['id'])
        return job

    def job(self, job_id):
        with self.lock:
            if job_id not in self.jobs or self.jobs[job_id]['state'] == 'deleted':
                raise Refused('no such job', 404)
            return dict(self.jobs[job_id])

    def listing(self):
        with self.lock:
            return sorted((dict(j) for j in self.jobs.values() if j['state'] != 'deleted'), key=lambda j: j['created'], reverse=True)[:KEEP]

    def image_path(self, job_id, thumb=False):
        self.job(job_id)
        path = self.out / f'{job_id}.jpg' if thumb and (self.out / f'{job_id}.jpg').is_file() else self.out / f'{job_id}.png'
        if not path.is_file():
            raise Refused('the image is not kept (or not made yet)', 404)
        return path

    def delete(self, job_id):
        """Remove a finished job: its photo in Immich (to the trash) first, then the local copy and the list entry.

        When Immich refuses (for example the key lacks asset.delete) nothing is removed and the reason is shown."""
        job = self.job(job_id)
        if job['state'] not in DELETABLE:
            raise Refused('a job that is still being made cannot be deleted', 409)
        if job.get('asset'):
            try:
                self.immich.delete_asset(job['asset'])
            except Exception as error:
                raise Refused(f'the photo was not deleted in Immich, so nothing was removed: {error}', 502) from error
        for path in (self.out / f'{job_id}.png', self.out / f'{job_id}.jpg', self.src / f'{job_id}.img'):
            path.unlink(missing_ok=True)
        self.update(self.jobs[job_id], state='deleted', error=None)
        return {'deleted': job_id}

    def retry(self, job_id):
        job = self.job(job_id)
        if job['state'] != 'upload_failed':
            raise Refused('only a job whose upload failed can be retried', 409)
        self.update(self.jobs[job_id], state='uploading', error=None)
        threading.Thread(target=self._upload, args=(self.jobs[job_id],), daemon=True).start()
        return self.job(job_id)

    # --- the worker
    def run(self):
        while not self.stopped.is_set():
            try:
                first = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            batch, taken, made = [first], [first], []
            try:
                self._take_gpu(batch)
                while True:
                    job = self._next(batch, taken)
                    if job is None:
                        break
                    made.append(self._generate(job))
            except LeaseLost as error:  # whatever this lease session took and did not finish fails with the reason
                for job_id in taken:
                    if self.jobs[job_id]['state'] not in FINAL and job_id not in made:
                        self.update(self.jobs[job_id], state='failed', error=str(error))
            finally:
                self._give_back_gpu()
            for job_id in made:
                self._upload(self.jobs[job_id])
            self._prune()

    def _take_gpu(self, batch):
        self.update(self.jobs[batch[0]], state='waiting_gpu')
        self.lease.acquire('image')

    def _next(self, batch, taken):
        """The next job to make under the lease we hold: the first one, then whatever queued meanwhile."""
        if batch:
            job_id = batch.pop(0)
        else:
            try:
                job_id = self.queue.get_nowait()
            except queue.Empty:
                return None
            taken.append(job_id)
        return self.jobs[job_id]

    def _generate(self, job):
        self.lease.check()
        self.update(job, state='generating', started=now())
        try:
            source = (self.src / f'{job["id"]}.img').read_bytes() if job.get('source') else None
            preset = settings_of(job, self.presets)[1] if job.get('mode') != 'upscale' else None
            png = self.generator.generate(job, preset, check=self.lease.check, source=source)
            thumb = self.generator.thumbnail(png) if hasattr(self.generator, 'thumbnail') else None
        except LeaseLost:
            raise
        except Exception as error:  # a bad prompt or an out-of-memory must not stop the worker
            self.update(job, state='failed', error=f'generation failed: {error}')
            (self.src / f'{job["id"]}.img').unlink(missing_ok=True)
            return job['id']
        self.lease.check()
        text = describe(job, self.presets)
        png = png_text(png, {'Description': text, 'gflo-image': json.dumps({k: job.get(k) for k in ('mode', 'prompt', 'preset', 'size', 'seed', 'source')})})
        (self.out / f'{job["id"]}.png').write_bytes(png)
        if thumb:
            (self.out / f'{job["id"]}.jpg').write_bytes(thumb)
        self.update(job, state='uploading', generated=now())
        return job['id']

    def _give_back_gpu(self):
        try:
            self.generator.unload()
        finally:
            self.lease.release()

    def _upload(self, job):
        path = self.out / f'{job["id"]}.png'
        if job['state'] != 'uploading' or not path.exists():
            return
        try:
            asset, album, warning = self.immich.publish(f'{job["id"]}.png', path.read_bytes(), job['created'], describe(job, self.presets))
        except Exception as error:
            self.update(job, state='upload_failed', error=str(error))
            return
        self.update(job, state='done', error=None, warning=warning, asset=asset, album=album, link=self.immich.asset_link(asset))

    def _prune(self):
        files = sorted(self.out.glob('*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[KEEP:]:
            if self.jobs.get(path.stem, {}).get('state') in FINAL and self.jobs[path.stem]['state'] != 'upload_failed':
                path.unlink(missing_ok=True)
                (self.out / f'{path.stem}.jpg').unlink(missing_ok=True)
                (self.src / f'{path.stem}.img').unlink(missing_ok=True)


# ---------------------------------------------------------------- HTTP

def make_handler(service, hosts):
    page = (HERE / 'index.html').read_bytes()

    class Handler(BaseHTTPRequestHandler):
        server_version = 'gflo-image'

        def log_message(self, fmt, *args):
            print(f'{self.address_string()} {fmt % args}', file=sys.stderr)

        def send(self, code, body, kind='application/json'):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                                                         "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def guard(self, post, body=True):  # body: False = no JSON body expected (a delete, an upload)
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0].lower()
            if host not in hosts:
                raise Refused('unknown host name', 403)
            if post:
                origin = self.headers.get('Origin')
                if origin and (origin.split('://', 1)[-1].rsplit(':', 1)[0].lower() not in hosts):
                    raise Refused('cross-site request refused', 403)
                if body and not (self.headers.get('Content-Type') or '').startswith('application/json'):
                    raise Refused('send JSON', 415)

        def handle_any(self, post, delete=False):
            try:
                path = self.path.split('?', 1)[0]
                upload = post and path == '/api/upload'
                self.guard(post or delete, body=not (delete or upload))
                get = not post and not delete
                if upload:
                    length = int(self.headers.get('Content-Length') or 0)
                    if not 0 < length <= MAX_UPLOAD:
                        raise Refused(f'the image must be 1 byte to {MAX_UPLOAD // 2 ** 20} MB', 413)
                    if not (self.headers.get('Content-Type') or '').startswith('image/'):
                        raise Refused('send the image as its own content (image/png, image/jpeg or image/webp)', 415)
                    return self.send(201, service.store_upload(self.rfile.read(length)))
                if get and path == '/':
                    return self.send(200, page, 'text/html; charset=utf-8')
                if get and path == '/health':
                    return self.send(200, {'ok': True, 'service': 'gflo-image'})
                if get and path == '/api/presets':
                    return self.send(200, service.presets)
                if get and path == '/api/jobs':
                    return self.send(200, service.listing())
                if post and path == '/api/generate':
                    length = int(self.headers.get('Content-Length') or 0)
                    if not 0 < length <= 16384:
                        raise Refused('a JSON body of at most 16 KB is required')
                    try:
                        body = json.loads(self.rfile.read(length))
                    except ValueError:
                        raise Refused('the body is not JSON') from None
                    if not isinstance(body, dict):
                        raise Refused('the body must be a JSON object')
                    return self.send(202, service.submit(body))
                match = re.fullmatch(r'/api/jobs/([0-9a-f]{12})(/image|/thumb|/retry)?', path)
                if match:
                    job_id, tail = match.groups()
                    if get and tail is None:
                        return self.send(200, service.job(job_id))
                    if get and tail == '/image':
                        return self.send(200, service.image_path(job_id).read_bytes(), 'image/png')
                    if get and tail == '/thumb':
                        path = service.image_path(job_id, thumb=True)
                        return self.send(200, path.read_bytes(), 'image/jpeg' if path.suffix == '.jpg' else 'image/png')
                    if post and tail == '/retry':
                        return self.send(202, service.retry(job_id))
                    if delete and tail is None:
                        return self.send(200, service.delete(job_id))
                raise Refused('not found', 404)
            except Refused as error:
                self.send(error.code, {'error': str(error)})
            except Exception as error:  # never leak a traceback to the page
                print(f'error: {error!r}', file=sys.stderr)
                self.send(500, {'error': 'internal error'})

        def do_GET(self):
            self.handle_any(False)

        def do_POST(self):
            self.handle_any(True)

        def do_DELETE(self):
            self.handle_any(False, delete=True)

    return Handler


def build_server(service, bind, port, hosts):
    return ThreadingHTTPServer((bind, port), make_handler(service, hosts))


def main():
    env = os.environ
    bind, port = env.get('IMAGE_BIND', '100.64.0.5'), int(env.get('IMAGE_PORT', '18200'))
    if bind in ('0.0.0.0', '', '::'):
        sys.exit('IMAGE_BIND must be the mesh address, never all interfaces')
    for key in ('IMMICH_URL', 'IMMICH_API_KEY'):
        if not env.get(key):
            sys.exit(f'{key} is required (see ops/image/launch.py)')
    from generator import Generator  # lazy: torch is only in the image
    presets = load_presets()
    service = Service(env.get('IMAGE_DATA', '/data'), presets,
                      Lease(env.get('GPU_LEASE_CMD', 'python3 /opt/gpu/lease.py'), int(env['IMAGE_LEASE_TTL_S']) if env.get('IMAGE_LEASE_TTL_S') else None,
                            int(env.get('IMAGE_LEASE_WAIT_S', '7200'))),
                      Immich(env['IMMICH_URL'], env['IMMICH_API_KEY'], env.get('IMMICH_ALBUM', 'Generated')),
                      Generator(presets, env.get('IMAGE_MODELS', '/models')))
    hosts = {PUBLIC_HOST, bind, 'localhost', '127.0.0.1', *filter(None, env.get('IMAGE_HOSTS', '').lower().split(','))}
    threading.Thread(target=service.run, daemon=True).start()
    print(f'gflo-image on {bind}:{port}', file=sys.stderr)
    build_server(service, bind, port, hosts).serve_forever()


if __name__ == '__main__':
    main()
