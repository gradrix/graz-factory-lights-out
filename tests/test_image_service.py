"""Image service (ops/image/service.py): photo into an Immich album, the GPU at top priority, the page reachable from the mesh only."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ops' / 'image'))

import service  # noqa: E402

LEASE = f'{sys.executable} {ROOT / "ops/gpu/lease.py"}'
def make_png():
    def chunk(kind, body):
        return len(body).to_bytes(4, 'big') + kind + body + zlib.crc32(kind + body).to_bytes(4, 'big')
    header = (1).to_bytes(4, 'big') * 2 + bytes([8, 2, 0, 0, 0])
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(b'\0\0\0\0')) + chunk(b'IEND', b'')


REAL_PNG = make_png()
PNG = b'\x89PNG\r\n\x1a\n'  # what every generated image starts with


def wait_for(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError('timed out waiting for the condition')


class FakeImmich:
    """Immich 3.x API subset: records every call; `fail` makes the next calls answer with that status."""

    def __init__(self, albums=None):
        self.calls, self.fail, self.albums = [], 0, list(albums or [])
        self.assets, self.gate, self.deny_delete, self.deleted = 0, None, False, []
        self.deny_update, self.descriptions = False, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                outer.calls.append((self.command, self.path, self.headers.get('x-api-key'), self.headers.get('Content-Type'), body))
                if self.headers.get('x-api-key') != 'secret':
                    return self.reply(401, {'message': 'Invalid API key'})
                if outer.gate:
                    outer.gate.wait(10)
                if outer.fail:
                    return self.reply(outer.fail, {'message': 'down'})
                if self.command == 'PUT' and re.fullmatch(r'/api/assets/[^/]+', self.path):
                    if outer.deny_update:
                        return self.reply(403, {'message': 'Missing required permission: asset.update'})
                    outer.descriptions.append((self.path.rsplit('/', 1)[1], json.loads(body)['description']))
                    return self.reply(200, {'id': self.path.rsplit('/', 1)[1]})
                if (self.command, self.path) == ('DELETE', '/api/assets'):
                    if outer.deny_delete:
                        return self.reply(403, {'message': 'Missing required permission: asset.delete'})
                    outer.deleted.append(json.loads(body))
                    self.send_response(204)
                    self.end_headers()
                    return
                if (self.command, self.path) == ('POST', '/api/assets'):
                    outer.assets += 1
                    return self.reply(201, {'id': f'asset{outer.assets}', 'status': 'created'})
                if (self.command, self.path) == ('GET', '/api/albums'):
                    return self.reply(200, outer.albums)
                if (self.command, self.path) == ('POST', '/api/albums'):
                    album = {'id': 'album1', 'albumName': json.loads(body)['albumName']}
                    outer.albums.append(album)
                    return self.reply(201, album)
                if self.command == 'PUT' and re.fullmatch(r'/api/albums/[^/]+/assets', self.path):
                    return self.reply(200, [{'id': i, 'success': True} for i in json.loads(body)['ids']])
                self.reply(404, {})

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeGenerator:
    def __init__(self, lease_dir, events):
        self.lease_dir, self.events = lease_dir, events
        self.fail_on, self.gate, self.holders, self.waiting, self.checked, self.sources, self.jobs_seen = None, None, [], [], 0, [], []

    def generate(self, job, preset, check, source=None):
        status = json.loads(subprocess.run([*LEASE.split(), 'status'], capture_output=True, text=True, check=True,
                                           env=dict(os.environ, GPU_LEASE_DIR=self.lease_dir)).stdout)
        self.holders.append(status['holder'])
        self.waiting.append([w['name'] for w in status['waiting']])
        self.events.append(('generate', job['id']))
        self.sources.append(source)
        self.jobs_seen.append(dict(job))
        if self.gate:
            self.gate.wait(10)
        check()
        self.checked += 1
        if self.fail_on and self.fail_on in job['prompt']:
            raise RuntimeError('CUDA out of memory')
        return REAL_PNG

    def thumbnail(self, png):
        return b'\xff\xd8\xff thumbnail of ' + str(len(png)).encode()

    def unload(self):
        self.events.append(('unload',))


def presets():
    return service.load_presets()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = dict(os.environ)
        self.lease_dir = str(Path(self.tmp.name) / 'lease')
        os.environ.update(GPU_LEASE_DIR=self.lease_dir, GPU_LEASE_POLL='0.05')
        os.environ.pop('GPU_LEASE_ID', None)
        self.events = []
        self.immich = FakeImmich()
        self.generator = FakeGenerator(self.lease_dir, self.events)
        self.make()

    def make(self, key='secret', limit=service.MAX_PENDING, **lease):
        self.lease = service.Lease(LEASE, **{'ttl': 5, 'wait_s': 30, 'renew_every': 0.2, **lease})
        self.client = service.Immich(self.immich.url, key, 'Generated')
        self.service = service.Service(Path(self.tmp.name) / 'data', presets(), self.lease, self.client, self.generator, limit)
        self.worker = threading.Thread(target=self.service.run, daemon=True)
        self.worker.start()

    def tearDown(self):
        self.service.stopped.set()
        self.worker.join(5)
        self.immich.close()
        os.environ.clear()
        os.environ.update(self.saved)
        self.tmp.cleanup()

    def state(self, job_id):
        return self.service.job(job_id)['state']

    def done(self, job_id, final=('done',)):
        wait_for(lambda: self.state(job_id) in service.FINAL)
        self.assertIn(self.state(job_id), final, self.service.job(job_id))
        return self.service.job(job_id)

    def lease_status(self):
        return json.loads(subprocess.run([*LEASE.split(), 'status'], capture_output=True, text=True, check=True).stdout)


class Flow(Base):
    def test_photo_reaches_the_album_and_the_gpu_is_given_back_before_the_upload(self):
        job = self.service.submit({'prompt': 'a blue mug'})
        done = self.done(job['id'])
        self.assertEqual(done['link'], f'{self.immich.url}/photos/asset1')
        self.assertEqual(self.generator.holders[0]['cls'], 'interactive')
        self.assertEqual(self.generator.holders[0]['kind'], 'media')
        self.assertEqual(self.events, [('generate', job['id']), ('unload',)])
        self.assertIsNone(self.lease_status()['holder'])
        methods = [(c[0], c[1]) for c in self.immich.calls]
        self.assertEqual(methods, [('POST', '/api/assets'), ('PUT', '/api/assets/asset1'), ('GET', '/api/albums'), ('POST', '/api/albums')])
        upload = self.immich.calls[0]
        self.assertEqual(upload[2], 'secret')
        self.assertTrue(upload[3].startswith('multipart/form-data; boundary='))
        for needle in (b'name="assetData"; filename="%s.png"' % job['id'].encode(), b'name="fileCreatedAt"', b'name="fileModifiedAt"', PNG):
            self.assertIn(needle, upload[4])
        self.assertEqual(json.loads(self.immich.calls[3][4]), {'albumName': 'Generated', 'assetIds': ['asset1']})

    def test_an_existing_album_is_reused(self):
        self.immich.albums.append({'id': 'existing', 'albumName': 'Generated'})
        self.done(self.service.submit({'prompt': 'x'})['id'])
        self.assertIn(('PUT', '/api/albums/existing/assets'), [(c[0], c[1]) for c in self.immich.calls])
        self.assertNotIn(('POST', '/api/albums'), [(c[0], c[1]) for c in self.immich.calls])

    def test_images_queued_while_generating_share_one_lease_and_one_pipeline_load(self):
        self.generator.gate = threading.Event()
        first = self.service.submit({'prompt': 'one'})
        wait_for(lambda: self.state(first['id']) == 'generating')
        rest = [self.service.submit({'prompt': name}) for name in ('two', 'three')]
        self.generator.gate.set()
        for job in [first, *rest]:
            self.done(job['id'])
        self.assertEqual([e[0] for e in self.events], ['generate', 'generate', 'generate', 'unload'])
        self.assertEqual(len({h['id'] for h in self.generator.holders}), 1)

    def test_a_failed_generation_fails_that_job_only(self):
        self.generator.fail_on = 'boom'
        bad = self.service.submit({'prompt': 'boom'})
        good = self.service.submit({'prompt': 'fine'})
        self.assertIn('out of memory', self.done(bad['id'], ('failed',))['error'])
        self.done(good['id'])
        self.assertIsNone(self.lease_status()['holder'])

    def test_the_gpu_is_free_while_a_slow_immich_is_still_receiving_the_photo(self):
        self.immich.gate = threading.Event()
        job = self.service.submit({'prompt': 'x'})
        wait_for(lambda: self.immich.calls)  # the upload has started and is held open
        self.assertEqual(self.state(job['id']), 'uploading')
        self.assertIsNone(self.lease_status()['holder'])
        self.immich.gate.set()
        self.done(job['id'])

    def test_an_immich_outage_keeps_the_photo_and_a_retry_publishes_it(self):
        self.immich.fail = 503
        job = self.done(self.service.submit({'prompt': 'x'})['id'], ('upload_failed',))
        self.assertIn('503', job['error'])
        self.assertIsNone(self.lease_status()['holder'])  # the GPU never waited for Immich
        self.assertTrue(self.service.image_path(job['id']).read_bytes().startswith(PNG))
        self.immich.fail = 0
        self.service.retry(job['id'])
        self.assertEqual(self.done(job['id'])['asset'], 'asset1')

    def test_a_wrong_immich_key_is_a_visible_upload_failure_not_a_lost_photo(self):
        self.make(key='wrong')
        job = self.done(self.service.submit({'prompt': 'x'})['id'], ('upload_failed',))
        self.assertIn('401', job['error'])

    def test_a_lease_that_cannot_be_renewed_stops_the_job(self):
        self.generator.gate = threading.Event()
        job = self.service.submit({'prompt': 'x'})
        wait_for(lambda: self.state(job['id']) == 'generating')
        subprocess.run([*LEASE.split(), 'release', self.lease.id], check=True)  # the scheduler reaped it
        wait_for(lambda: self.lease.lost)
        self.generator.gate.set()
        self.assertIn('lease was lost', self.done(job['id'], ('failed',))['error'])
        self.assertEqual(self.immich.calls, [])  # nothing is published from a job that lost the GPU

    def test_by_default_the_lease_is_held_by_the_service_process_with_no_ttl(self):
        self.make(ttl=None)
        self.done(self.service.submit({'prompt': 'x'})['id'])
        holder = self.generator.holders[-1]
        self.assertEqual((holder['pid'], holder['ttl'], holder['cls'], holder['kind']), (os.getpid(), None, 'interactive', 'media'))
        self.assertEqual(self.lease_status()['holder'], None)  # given back after the job

    def test_a_gpu_that_is_never_granted_fails_the_job_with_the_reason(self):
        blocker = subprocess.run([*LEASE.split(), 'acquire', '--name', 'game', '--class', 'interactive', '--ttl', '600'],
                                 capture_output=True, text=True, check=True).stdout.strip()
        self.make(wait_s=1)
        job = self.service.submit({'prompt': 'x'})
        self.assertIn('GPU was not granted', self.done(job['id'], ('failed',))['error'])
        subprocess.run([*LEASE.split(), 'release', blocker], check=True)

    def test_restart_marks_unfinished_jobs_and_keeps_unuploaded_photos(self):
        self.generator.gate = threading.Event()
        job = self.service.submit({'prompt': 'x'})
        wait_for(lambda: self.state(job['id']) == 'generating')
        again = service.Service(Path(self.tmp.name) / 'data', presets(), self.lease, self.client, self.generator)
        self.assertEqual(again.job(job['id'])['state'], 'failed')
        self.assertIn('restarted', again.job(job['id'])['error'])
        self.generator.gate.set()


def itxt(png):
    """{keyword: text} of the iTXt chunks of PNG, checking every chunk's CRC."""
    found, pos = {}, 8
    while pos < len(png):
        length, kind = int.from_bytes(png[pos:pos + 4], 'big'), png[pos + 4:pos + 8]
        body, crc = png[pos + 8:pos + 8 + length], png[pos + 8 + length:pos + 12 + length]
        assert zlib.crc32(kind + body).to_bytes(4, 'big') == crc, kind
        if kind == b'iTXt':
            key, rest = body.split(b'\0', 1)
            found[key.decode()] = rest[4:].decode('utf-8')  # compression flag and method, empty language and translation
        pos += 12 + length
    return found


class Features(Base):
    def test_the_description_carries_the_prompt_then_a_line_with_model_and_settings_in_immich_and_in_the_file(self):
        job = self.done(self.service.submit({'prompt': 'a blue mug', 'preset': 'quality', 'size': '768x1152', 'seed': 42})['id'])
        text = self.immich.descriptions[0][1]
        self.assertEqual(self.immich.descriptions[0][0], 'asset1')
        self.assertTrue(text.startswith('a blue mug\n\n'), text)
        self.assertEqual(text.splitlines()[-1], 'Made with Qwen-Image-2.1 Uncensored Omni (GGUF Q8_0) · quality (35 steps, CFG 5.0) · 768x1152 · seed 42')
        in_file = itxt(self.service.image_path(job['id']).read_bytes())
        self.assertEqual(in_file['Description'], text)
        self.assertEqual(json.loads(in_file['gflo-image'])['seed'], 42)
        self.assertTrue(self.immich.calls[0][4].count(b'iTXt') == 2)  # the uploaded bytes carry it

    def test_a_key_that_may_not_set_descriptions_still_publishes_and_says_so(self):
        self.immich.deny_update = True
        job = self.done(self.service.submit({'prompt': 'x'})['id'])
        self.assertIn('asset.update', job['warning'])
        self.assertEqual(job['asset'], 'asset1')
        self.assertIn('Description', itxt(self.service.image_path(job['id']).read_bytes()))

    def test_png_text_leaves_other_bytes_alone(self):
        self.assertEqual(service.png_text(b'not a png', {'a': 'b'}), b'not a png')
        out = service.png_text(REAL_PNG, {'Description': 'häi 🦊'})
        self.assertEqual(itxt(out)['Description'], 'häi 🦊')
        self.assertTrue(out.startswith(REAL_PNG[:33]) and out.endswith(REAL_PNG[33:]))

    def test_edit_sends_the_source_image_and_describes_the_change(self):
        source = self.done(self.service.submit({'prompt': 'a red kite'})['id'])
        job = self.done(self.service.submit({'mode': 'edit', 'prompt': 'make the kite green', 'source': {'job': source['id']}, 'seed': 5})['id'])
        self.assertEqual(self.generator.sources[-1], self.service.image_path(source['id']).read_bytes())
        text = self.immich.descriptions[-1][1]
        self.assertIn('make the kite green', text)
        self.assertIn(f'Edited with Qwen-Image-2.1 Uncensored Omni (GGUF Q8_0) · fast (4 steps, CFG 1.0, Turbo LoRA) · seed 5 · from result {source["id"]}', text)
        self.assertEqual(job['mode'], 'edit')

    def test_an_edit_survives_deleting_its_source(self):
        source = self.done(self.service.submit({'prompt': 'a red kite'})['id'])
        saved = self.service.image_path(source['id']).read_bytes()
        self.generator.gate = threading.Event()
        job = self.service.submit({'mode': 'edit', 'prompt': 'greener', 'source': {'job': source['id']}})
        self.service.delete(source['id'])
        self.generator.gate.set()
        self.done(job['id'])
        self.assertEqual(self.generator.sources[-1], saved)

    def test_upscale_keeps_the_source_prompt_and_names_the_method(self):
        source = self.done(self.service.submit({'prompt': 'a red kite'})['id'])
        job = self.done(self.service.submit({'mode': 'upscale', 'source': {'job': source['id']}})['id'])
        self.assertEqual((job['prompt'], job['preset'], job['size']), ('a red kite', None, None))
        text = self.immich.descriptions[-1][1]
        self.assertTrue(text.startswith('a red kite\n\nUpscaled to 3840 px on the long edge with Real-ESRGAN x4plus'), text)
        self.assertEqual(self.generator.sources[-1], self.service.image_path(source['id']).read_bytes())

    def test_an_uploaded_image_can_be_edited_or_upscaled(self):
        ref = self.service.store_upload(REAL_PNG)
        self.assertEqual(self.done(self.service.submit({'mode': 'upscale', 'source': ref})['id'])['mode'], 'upscale')
        job = self.done(self.service.submit({'mode': 'edit', 'prompt': 'add snow', 'source': ref})['id'])
        self.assertIn('from an uploaded image', self.immich.descriptions[-1][1])
        self.assertEqual(job['state'], 'done')

    def test_bad_modes_and_sources_are_refused(self):
        source = self.done(self.service.submit({'prompt': 'x'})['id'])
        bad = [{'mode': 'nope', 'prompt': 'x'}, {'mode': 'edit', 'prompt': 'x'}, {'mode': 'edit', 'source': {'job': source['id']}},
               {'mode': 'edit', 'prompt': 'x', 'source': {'job': '000000000000'}}, {'mode': 'edit', 'prompt': 'x', 'source': {'upload': 'abcdefabcdef'}},
               {'mode': 'edit', 'prompt': 'x', 'source': {'job': '../../etc/passwd'}}, {'mode': 'edit', 'prompt': 'x', 'source': 'abc'},
               {'mode': 'edit', 'prompt': 'x', 'source': {'job': source['id'], 'upload': 'a'}}, {'mode': 'upscale'}, {'mode': 'upscale', 'source': {}}]
        for body in bad:
            with self.assertRaises(service.Refused, msg=str(body)):
                self.service.submit(body)
        failed = self.service.submit({'prompt': 'x'})  # a result that never produced an image cannot be a source
        self.generator.fail_on = 'boom'
        broken = self.done(self.service.submit({'prompt': 'boom'})['id'], ('failed',))
        with self.assertRaises(service.Refused):
            self.service.submit({'mode': 'upscale', 'source': {'job': broken['id']}})
        self.done(failed['id'])

    def test_uploads_must_be_images_of_a_sane_size(self):
        for data, code in [(b'', 413), (b'GIF89a....', 415), (b'<html>', 415), (b'RIFF1234WAVE', 415), (b'x' * (service.MAX_UPLOAD + 1), 413)]:
            with self.assertRaises(service.Refused) as caught:
                self.service.store_upload(data)
            self.assertEqual(caught.exception.code, code, data[:12])
        for data in (REAL_PNG, b'\xff\xd8\xff\xe0' + b'0' * 20, b'RIFF1234WEBPVP8 '):
            self.assertIn('upload', self.service.store_upload(data))

    def test_failed_and_deleted_jobs_leave_no_source_copy_behind(self):
        ref = self.service.store_upload(REAL_PNG)
        self.generator.fail_on = 'boom'
        failed = self.done(self.service.submit({'mode': 'edit', 'prompt': 'boom', 'source': ref})['id'], ('failed',))
        ok = self.done(self.service.submit({'mode': 'edit', 'prompt': 'fine', 'source': ref})['id'])
        self.service.delete(ok['id'])
        self.assertEqual(list(self.service.src.glob('*.img')), [])
        self.assertTrue(failed['id'])


class Delete(Base):
    def test_deleting_a_job_trashes_the_photo_in_immich_and_removes_the_local_copy_and_the_entry(self):
        job = self.done(self.service.submit({'prompt': 'x'})['id'])
        path = self.service.image_path(job['id'])
        self.service.delete(job['id'])
        self.assertEqual(self.immich.deleted, [{'ids': ['asset1'], 'force': False}])  # to the trash, not forced
        self.assertFalse(path.exists())
        self.assertEqual(self.service.listing(), [])
        with self.assertRaises(service.Refused):
            self.service.job(job['id'])
        again = service.Service(Path(self.tmp.name) / 'data', presets(), self.lease, self.client, self.generator)
        self.assertEqual(again.listing(), [])  # stays deleted after a restart

    def test_when_immich_refuses_nothing_is_removed_and_the_reason_is_shown(self):
        job = self.done(self.service.submit({'prompt': 'x'})['id'])
        self.immich.deny_delete = True
        with self.assertRaises(service.Refused) as caught:
            self.service.delete(job['id'])
        self.assertEqual(caught.exception.code, 502)
        self.assertIn('asset.delete', str(caught.exception))
        self.assertEqual(self.state(job['id']), 'done')
        self.assertTrue(self.service.image_path(job['id']).exists())

    def test_a_failed_job_without_a_photo_is_deleted_without_calling_immich(self):
        self.generator.fail_on = 'boom'
        job = self.done(self.service.submit({'prompt': 'boom'})['id'], ('failed',))
        calls = len(self.immich.calls)
        self.service.delete(job['id'])
        self.assertEqual((len(self.immich.calls), self.service.listing()), (calls, []))

    def test_a_job_still_being_made_cannot_be_deleted(self):
        self.generator.gate = threading.Event()
        job = self.service.submit({'prompt': 'x'})
        wait_for(lambda: self.state(job['id']) == 'generating')
        with self.assertRaises(service.Refused) as caught:
            self.service.delete(job['id'])
        self.assertEqual(caught.exception.code, 409)
        self.generator.gate.set()
        self.done(job['id'])


class Priority(Base):
    def test_an_image_goes_before_a_waiting_factory_run_and_after_nothing_but_the_current_safe_point(self):
        def lease(*args):
            return subprocess.run([*LEASE.split(), *args], capture_output=True, text=True, check=True).stdout.strip()

        batch = lease('acquire', '--name', 'bench', '--class', 'batch', '--ttl', '600')
        waiting = subprocess.Popen([*LEASE.split(), 'acquire', '--name', 'factory-run', '--class', 'factory', '--ttl', '600'],
                                   stdout=subprocess.PIPE, text=True)
        wait_for(lambda: len(self.lease_status()['waiting']) == 1)
        job = self.service.submit({'prompt': 'x'})
        wait_for(lambda: len(self.lease_status()['waiting']) == 2)
        lease('release', batch)  # the benchmark reached its safe point and gave way
        self.done(job['id'])
        self.assertEqual(self.generator.holders[0]['name'], 'image')
        self.assertEqual(self.generator.waiting[0], ['factory-run'], 'the factory run waited while the image was made')
        self.assertEqual(waiting.wait(10), 0, 'and got the GPU when the image was done')


class Models(Base):
    """The model registry: choice per job, settings overrides, and the upscale option on any job."""

    def test_each_model_is_stored_with_its_effective_settings_and_described(self):
        job = self.done(self.service.submit({'prompt': 'a fox', 'model': 'z-image-turbo'})['id'])
        self.assertEqual((job['model'], job['preset'], job['steps'], job['cfg']), ('z-image-turbo', 'fast', 9, 0.0))
        self.assertEqual(self.generator.jobs_seen[-1]['model'], 'z-image-turbo')
        self.assertIn('Made with Z-Image-Turbo (6B, Alibaba) · fast (9 steps, CFG 0.0) · 1024x1024 · seed', self.immich.descriptions[-1][1])
        default = self.done(self.service.submit({'prompt': 'a fox'})['id'])
        self.assertEqual((default['model'], default['preset'], default['steps'], default['cfg'], default['negative']), ('qwen-omni', 'fast', 4, 1.0, ' '))
        self.assertIn('Turbo LoRA', self.immich.descriptions[-1][1])

    def test_overrides_are_validated_and_reach_the_generator_and_the_description(self):
        job = self.done(self.service.submit({'prompt': 'a fox', 'model': 'z-image', 'preset': 'quality', 'steps': 40, 'cfg': 6.5,
                                             'negative': 'blurry, text'})['id'])
        seen = self.generator.jobs_seen[-1]
        self.assertEqual((seen['steps'], seen['cfg'], seen['negative']), (40, 6.5, 'blurry, text'))
        text = self.immich.descriptions[-1][1]
        self.assertIn('quality (40 steps, CFG 6.5)', text)
        self.assertIn('negative prompt: blurry, text', text)
        for bad in ({'steps': 0}, {'steps': 101}, {'steps': 1.5}, {'steps': True}, {'cfg': -1}, {'cfg': 21}, {'cfg': 'x'}, {'cfg': False},
                    {'negative': 'x' * 1001}, {'negative': 5}, {'model': 'sdxl'}, {'preset': 'ultra'}, {'model': 'z-image', 'preset': 'turbo'}):
            with self.assertRaises(service.Refused, msg=str(bad)):
                self.service.submit({'prompt': 'a fox', **bad})
        self.assertEqual(job['state'], 'done')

    def test_a_model_that_cannot_edit_or_is_too_small_for_the_size_is_refused(self):
        source = self.done(self.service.submit({'prompt': 'a fox'})['id'])
        with self.assertRaises(service.Refused) as refused:
            self.service.submit({'mode': 'edit', 'prompt': 'greener', 'model': 'z-image-turbo', 'source': {'job': source['id']}})
        self.assertIn('cannot do "edit"', str(refused.exception))
        edit = self.done(self.service.submit({'mode': 'edit', 'prompt': 'greener', 'model': 'flux2-klein-4b', 'source': {'job': source['id']}})['id'])
        self.assertEqual(edit['model'], 'flux2-klein-4b')
        with self.assertRaises(service.Refused) as refused:
            self.service.submit({'prompt': 'a fox', 'size': '2048x2048'})  # Qwen: at most 2.4 megapixels
        self.assertIn('megapixels', str(refused.exception))
        self.assertEqual(self.service.submit({'prompt': 'a fox', 'size': '2048x2048', 'model': 'z-image-turbo'})['size'], '2048x2048')

    def test_upscale_is_an_option_of_a_generate_or_edit_job_and_validated(self):
        job = self.done(self.service.submit({'prompt': 'a fox', 'upscale': {'target': 7680}})['id'])
        self.assertEqual(job['upscale'], {'target': 7680, 'engine': 'esrgan'})
        self.assertEqual(self.generator.jobs_seen[-1]['upscale'], {'target': 7680, 'engine': 'esrgan'})
        text = self.immich.descriptions[-1][1]
        self.assertIn('Made with Qwen-Image-2.1', text)
        self.assertIn('Upscaled to 7680 px on the long edge with Real-ESRGAN x4plus', text)
        plain = self.done(self.service.submit({'prompt': 'a fox'})['id'])
        self.assertIsNone(plain['upscale'])
        self.assertNotIn('Upscaled', self.immich.descriptions[-1][1])
        only = self.done(self.service.submit({'mode': 'upscale', 'source': {'job': plain['id']}, 'upscale': {'target': 2560}})['id'])
        self.assertEqual(only['upscale'], {'target': 2560, 'engine': 'esrgan'})
        for bad in ({'target': 1234}, {'target': '3840'}, {'target': True}, {'target': None, 'x': 1}):
            with self.assertRaises(service.Refused, msg=str(bad)):
                self.service.submit({'prompt': 'a fox', 'upscale': bad})

    def test_upscale_engine_is_validated_stored_and_described(self):
        job = self.done(self.service.submit({'prompt': 'a fox', 'upscale': {'target': 5120, 'engine': 'seedvr2-7b'}})['id'])
        self.assertEqual(job['upscale'], {'target': 5120, 'engine': 'seedvr2-7b'})
        self.assertIn('Upscaled to 5120 px on the long edge with SeedVR2 7B sharp', self.immich.descriptions[-1][1])
        for bad in ({'target': 7680, 'engine': 'seedvr2-3b'}, {'target': 3840, 'engine': 'nope'}, {'target': 3840, 'engine': ['esrgan']}):
            with self.assertRaises(service.Refused, msg=str(bad)):
                self.service.submit({'prompt': 'a fox', 'upscale': bad})
        self.assertEqual(self.service.submit({'prompt': 'a fox', 'upscale': {'target': 7680}})['upscale']['engine'], 'esrgan')

    def test_loras_are_validated_per_model_stored_and_described(self):
        job = self.done(self.service.submit({'prompt': 'a fox', 'model': 'z-image-turbo', 'loras': [{'id': 'nsfw-master-zit'}, {'id': 'cyberrealistic-zit', 'scale': 0.5}]})['id'])
        self.assertEqual(job['loras'], [{'id': 'nsfw-master-zit', 'scale': 0.8}, {'id': 'cyberrealistic-zit', 'scale': 0.5}])
        self.assertEqual(self.generator.jobs_seen[-1]['loras'], job['loras'])
        self.assertIn('LoRA NSFW MASTER (community LoRA) 0.8, CyberRealistic v5 (rank-64 extract) 0.5', self.immich.descriptions[-1][1])
        self.assertEqual(self.done(self.service.submit({'prompt': 'a fox'})['id'])['loras'], [])
        zit = {'prompt': 'a fox', 'model': 'z-image-turbo'}
        for bad in ([{'id': 'nsfw-master-zit'}] * 2, [{'id': 'nope'}], [{'id': 'nsfw-master-zit', 'scale': 2}], [{'id': 'nsfw-master-zit', 'scale': True}],
                    [{'id': 'nsfw-master-zit', 'scale': 0}], 'nsfw-master-zit', [{'id': 'pornmaster-zit'}] * 4):
            with self.assertRaises(service.Refused, msg=str(bad)):
                self.service.submit({**zit, 'loras': bad})
        with self.assertRaises(service.Refused):  # a Z-Image-Turbo LoRA does not fit Qwen
            self.service.submit({'prompt': 'a fox', 'loras': [{'id': 'nsfw-master-zit'}]})

    def test_a_small_thumbnail_is_kept_served_and_removed_with_the_result(self):
        job = self.done(self.service.submit({'prompt': 'a fox'})['id'])
        self.assertTrue(self.service.image_path(job['id'], thumb=True).name.endswith('.jpg'))
        self.assertTrue(self.service.image_path(job['id']).name.endswith('.png'))
        self.service.delete(job['id'])
        self.assertEqual(list(self.service.out.glob(f'{job["id"]}.*')), [])

    def test_jobs_written_before_the_registry_still_describe_and_retry(self):
        old = {'id': 'aaaaaaaaaaaa', 'state': 'upload_failed', 'mode': 'generate', 'prompt': 'old fox', 'preset': 'quality', 'size': '1024x1024',
               'seed': 5, 'created': service.now(), 'updated': service.now()}
        self.assertIn('Made with Qwen-Image-2.1 Uncensored Omni (GGUF Q8_0) · quality (35 steps, CFG 5.0) · 1024x1024 · seed 5', service.describe(old, presets()))
        self.assertIn('Upscaled to 3840 px', service.describe({**old, 'mode': 'upscale', 'preset': None, 'prompt': ''}, presets()))


class Http(Base):
    def setUp(self):
        super().setUp()
        self.hosts = {service.PUBLIC_HOST, '127.0.0.1'}
        self.server = service.build_server(self.service, '127.0.0.1', 0, self.hosts)
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={**({'Content-Type': 'application/json'} if method == 'POST' else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read(), error.headers

    def test_page_presets_health_and_a_whole_generation_over_http(self):
        status, body, _ = self.call('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'<form id="form">', body)
        csp = self.call('GET', '/')[2]['Content-Security-Policy']
        self.assertIn('img-src \'self\' data: blob:', csp)  # the page previews a chosen file as a blob
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(json.loads(self.call('GET', '/api/presets')[1])['default_model'], 'qwen-omni')
        self.assertEqual(self.call('GET', '/health')[0], 200)
        status, body, _ = self.call('POST', '/api/generate', {'prompt': 'a red kite', 'preset': 'quality', 'size': '768x1152', 'seed': 7})
        self.assertEqual(status, 202)
        job = json.loads(body)
        self.assertEqual((job['preset'], job['size'], job['seed']), ('quality', '768x1152', 7))
        self.done(job['id'])
        shown = json.loads(self.call('GET', f'/api/jobs/{job["id"]}')[1])
        self.assertEqual(shown['state'], 'done')
        status, image, headers = self.call('GET', f'/api/jobs/{job["id"]}/image')
        self.assertEqual((status, headers['Content-Type']), (200, 'image/png'))
        self.assertTrue(image.startswith(PNG))
        self.assertEqual(json.loads(self.call('GET', '/api/jobs')[1])[0]['id'], job['id'])

    def test_bad_requests_are_refused_with_a_reason(self):
        cases = [({'prompt': ''}, 400), ({'prompt': '   '}, 400), ({}, 400), ({'prompt': 'x' * 2001}, 400),
                 ({'prompt': 'x', 'preset': 'nope'}, 400), ({'prompt': 'x', 'size': '99999x1'}, 400),
                 ({'prompt': 'x', 'seed': -1}, 400), ({'prompt': 'x', 'seed': True}, 400), ({'prompt': 'x', 'seed': '5'}, 400),
                 ({'prompt': 5}, 400)]
        for body, code in cases:
            status, answer, _ = self.call('POST', '/api/generate', body)
            self.assertEqual(status, code, body)
            self.assertIn('error', json.loads(answer))
        self.assertEqual(self.call('POST', '/api/generate', raw=b'not json')[0], 400)
        self.assertEqual(self.call('POST', '/api/generate', raw=b'[1]')[0], 400)
        self.assertEqual(self.call('POST', '/api/generate', raw=b'')[0], 400)
        self.assertEqual(self.call('GET', '/api/jobs/000000000000')[0], 404)
        self.assertEqual(self.call('GET', '/nothing')[0], 404)
        self.assertEqual(self.call('POST', '/api/jobs/000000000000/retry', {})[0], 404)
        self.assertEqual(self.service.listing(), [])

    def test_a_page_on_another_site_cannot_drive_the_service(self):
        ok = {'prompt': 'x'}
        for headers, code in [({'Host': 'evil.example'}, 403), ({'Host': 'image.ts.vpn.lmgx.site.evil.example'}, 403),
                              ({'Origin': 'https://evil.example'}, 403), ({'Origin': 'null'}, 403),
                              ({'Content-Type': 'text/plain'}, 415), ({'Content-Type': 'application/x-www-form-urlencoded'}, 415)]:
            self.assertEqual(self.call('POST', '/api/generate', ok, headers)[0], code, headers)
        self.assertEqual(self.call('GET', '/api/jobs', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.call('GET', '/', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.service.listing(), [])
        status, _, _ = self.call('POST', '/api/generate', ok, {'Origin': f'https://{service.PUBLIC_HOST}'})
        self.assertEqual(status, 202)

    def test_upload_endpoint_takes_image_bytes_only_and_from_the_page_only(self):
        post = lambda data, headers=None, ctype='image/png': self.call('POST', '/api/upload', raw=data, headers={'Content-Type': ctype, **(headers or {})})
        status, body, _ = post(REAL_PNG)
        self.assertEqual(status, 201)
        ref = json.loads(body)
        self.assertEqual(post(b'GIF89a....')[0], 415)
        self.assertEqual(post(REAL_PNG, ctype='application/json')[0], 415)
        self.assertEqual(post(REAL_PNG, {'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(post(REAL_PNG, {'Host': 'evil.example'})[0], 403)
        self.assertEqual(post(b'')[0], 413)
        status, body, _ = self.call('POST', '/api/generate', {'mode': 'upscale', 'source': ref})
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)['mode'], 'upscale')
        self.done(json.loads(body)['id'])

    def test_the_queue_is_capped(self):
        self.generator.gate = threading.Event()
        self.service.limit = 2
        self.assertEqual(self.call('POST', '/api/generate', {'prompt': 'a'})[0], 202)
        self.assertEqual(self.call('POST', '/api/generate', {'prompt': 'b'})[0], 202)
        self.assertEqual(self.call('POST', '/api/generate', {'prompt': 'c'})[0], 429)
        self.generator.gate.set()

    def test_delete_over_http_needs_the_same_guards_and_is_not_a_get(self):
        job = self.done(self.service.submit({'prompt': 'x'})['id'])
        for headers in ({'Host': 'evil.example'}, {'Origin': 'https://evil.example'}, {'Origin': 'null'}):
            self.assertEqual(self.call('DELETE', f'/api/jobs/{job["id"]}', headers=headers)[0], 403, headers)
        self.assertEqual(self.state(job['id']), 'done')
        self.assertEqual(self.immich.deleted, [])
        self.assertEqual(self.call('GET', f'/api/jobs/{job["id"]}')[0], 200)  # a plain GET never deletes
        self.assertEqual(self.call('DELETE', '/api/jobs/000000000000')[0], 404)
        self.assertEqual(self.call('DELETE', f'/api/jobs/{job["id"]}')[0], 200)
        self.assertEqual(self.call('GET', f'/api/jobs/{job["id"]}')[0], 404)
        self.assertEqual(self.call('GET', f'/api/jobs/{job["id"]}/image')[0], 404)

    def test_retry_only_applies_to_a_failed_upload(self):
        job = self.done(self.service.submit({'prompt': 'x'})['id'])
        self.assertEqual(self.call('POST', f'/api/jobs/{job["id"]}/retry', {})[0], 409)

    def test_no_traceback_reaches_the_page(self):
        original = self.service.listing
        self.service.listing = lambda: 1 / 0
        status, body, _ = self.call('GET', '/api/jobs')
        self.service.listing = original
        self.assertEqual((status, json.loads(body)), (500, {'error': 'internal error'}))


class Startup(unittest.TestCase):
    def test_the_service_refuses_to_listen_on_every_interface_and_needs_immich(self):
        saved = dict(os.environ)
        try:
            os.environ.update(IMAGE_BIND='0.0.0.0', IMMICH_URL='http://x', IMMICH_API_KEY='k')
            with self.assertRaises(SystemExit) as caught:
                service.main()
            self.assertIn('mesh address', str(caught.exception))
            os.environ.update(IMAGE_BIND='100.64.0.5')
            os.environ.pop('IMMICH_API_KEY')
            with self.assertRaises(SystemExit) as caught:
                service.main()
            self.assertIn('IMMICH_API_KEY', str(caught.exception))
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def test_presets_file_is_valid_and_rejects_nonsense(self):
        data = service.load_presets()
        self.assertEqual(set(data['models']['qwen-omni']['presets']), {'fast', 'quality'})
        self.assertEqual({m['family'] for m in data['models'].values()}, {'qwen21', 'zimage', 'flux2klein'})
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'p.json'

            def broken(**changes):
                models = json.loads(json.dumps(data['models']))
                models['qwen-omni'].update(changes.pop('qwen', {}))
                bad.write_text(json.dumps({**data, 'models': models, **changes}))
                with self.assertRaises(ValueError):
                    service.load_presets(bad)

            broken(qwen={'presets': {'x': {'steps': 0, 'cfg': 1}}, 'default_preset': 'x'})
            broken(qwen={'family': 'sdxl'})
            broken(qwen={'modes': []})
            broken(qwen={'max_pixels': 10})
            broken(qwen={'default_preset': 'nope'})
            broken(default_model='nope')
            broken(sizes=['1024x1024; rm'], default_size='1024x1024; rm')
            broken(sizes=['1000x1000'], default_size='1000x1000')  # not a multiple of 16
            broken(upscale={**data['upscale'], 'targets': [3840, 99999], 'default_target': 3840})
            broken(upscale={**data['upscale'], 'default_engine': 'nope'})
            broken(loras={'x': {**next(iter(data['loras'].values())), 'file': 'x.ckpt'}})
            broken(loras={'x': {**next(iter(data['loras'].values())), 'models': ['nope']}})


if __name__ == '__main__':
    unittest.main()
