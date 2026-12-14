import configparser
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from ops import serve


REGISTRY = {
    'image': 'sha256:' + 'a' * 64,
    'defaults': {'n-gpu-layers': 99, 'flash-attn': 'on', 'load-mode': 'dio'},
    'models': {
        'big-moe': {'files': ['big/Big-00001-of-00002.gguf', 'big/Big-00002-of-00002.gguf'],
                    'args': {'c': 262144, 'override-tensor': 'per_layer_token_embd=CPU'}},
        'small': {'files': ['small/Small.gguf'], 'args': {}},
        'absent': {'files': ['absent/Absent.gguf'], 'args': {'c': 4096}},
    },
}


class PresetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ('big/Big-00001-of-00002.gguf', 'big/Big-00002-of-00002.gguf', 'small/Small.gguf'):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(b'GGUF')

    def parse(self, text):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string('[__top__]\n' + text)
        return parser

    def test_only_models_with_every_file_present_are_served(self):
        text, missing = serve.render_preset(REGISTRY, self.root)
        ini = self.parse(text)
        self.assertEqual(sorted(s for s in ini.sections() if s not in ('__top__', '*')), ['big-moe', 'small'])
        self.assertEqual(missing, {'absent': ['absent/Absent.gguf']})

    def test_a_split_model_is_loaded_from_its_first_part_under_the_container_mount(self):
        ini = self.parse(serve.render_preset(REGISTRY, self.root)[0])
        self.assertEqual(ini['big-moe']['model'], serve.MOUNT + '/big/Big-00001-of-00002.gguf')
        self.assertEqual(ini['small']['model'], serve.MOUNT + '/small/Small.gguf')

    def test_model_arguments_and_shared_defaults_are_written(self):
        ini = self.parse(serve.render_preset(REGISTRY, self.root)[0])
        self.assertEqual(ini['big-moe']['c'], '262144')
        self.assertEqual(ini['big-moe']['override-tensor'], 'per_layer_token_embd=CPU')
        self.assertEqual(ini['*']['load-mode'], 'dio')
        self.assertEqual(ini['__top__']['version'], '1')

    def test_a_chat_template_override_is_mounted_and_named_in_the_preset(self):
        registry = dict(REGISTRY, models=dict(REGISTRY['models'], small={'files': ['small/Small.gguf'], 'chat_template': 'devstral2-24b-relaxed.jinja'}))
        ini = self.parse(serve.render_preset(registry, self.root)[0])
        self.assertEqual(ini['small']['chat-template-file'], serve.TEMPLATE_MOUNT + '/devstral2-24b-relaxed.jinja')
        args = serve.docker_args(registry, self.root, Path('/state'))
        self.assertIn(f'{serve.TEMPLATES}:{serve.TEMPLATE_MOUNT}:ro', args)

    def test_a_chat_template_outside_the_template_folder_or_missing_is_refused(self):
        for bad in ('../registry.json', 'no-such.jinja', '/etc/passwd'):
            registry = dict(REGISTRY, models={'small': {'files': ['small/Small.gguf'], 'chat_template': bad}})
            with self.assertRaises(ValueError, msg=bad):
                serve.render_preset(registry, self.root)

    def test_every_registered_template_exists(self):
        registry = json.loads((Path(serve.__file__).parent / 'models' / 'registry.json').read_text())
        for name, model in registry['models'].items():
            if 'chat_template' in model:
                self.assertTrue((serve.TEMPLATES / model['chat_template']).is_file(), name)

    def test_a_file_still_downloading_is_missing_when_its_size_is_recorded(self):
        registry = json.loads(json.dumps(REGISTRY))
        registry['models']['small']['sizes'] = [10]
        text, missing = serve.render_preset(registry, self.root)
        self.assertNotIn('[small]', text)
        self.assertEqual(missing['small'], ['small/Small.gguf'])
        registry['models']['small']['sizes'] = [4]
        self.assertNotIn('small', serve.render_preset(registry, self.root)[1])

    def test_a_partly_downloaded_split_model_is_missing(self):
        (self.root / 'big/Big-00002-of-00002.gguf').unlink()
        text, missing = serve.render_preset(REGISTRY, self.root)
        self.assertNotIn('[big-moe]', text)
        self.assertEqual(missing['big-moe'], ['big/Big-00002-of-00002.gguf'])

    def test_arguments_the_router_controls_are_refused(self):
        for key in ('host', 'port', 'api-key', 'api-key-file', 'model', 'alias'):
            registry = json.loads(json.dumps(REGISTRY))
            registry['models']['small']['args'] = {key: 'x'}
            with self.subTest(key=key), self.assertRaises(ValueError):
                serve.render_preset(registry, self.root)

    def test_a_value_that_could_break_the_ini_is_refused(self):
        registry = json.loads(json.dumps(REGISTRY))
        registry['models']['small']['args'] = {'chat-template': 'a\n[evil]\nmodel = /x'}
        with self.assertRaises(ValueError):
            serve.render_preset(registry, self.root)

    def test_model_names_are_plain_identifiers(self):
        registry = json.loads(json.dumps(REGISTRY))
        registry['models']['bad name]'] = registry['models'].pop('small')
        with self.assertRaises(ValueError):
            serve.render_preset(registry, self.root)


class VerifyTests(unittest.TestCase):
    def test_verify_reports_each_file_against_its_recorded_sha256(self):
        import hashlib
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "m").mkdir()
            (Path(root) / "m/a.gguf").write_bytes(b"GGUF-a")
            (Path(root) / "m/b.gguf").write_bytes(b"GGUF-b")
            model = {"files": ["m/a.gguf", "m/b.gguf", "m/c.gguf"],
                     "sha256": [hashlib.sha256(b"GGUF-a").hexdigest(), "0" * 64, "1" * 64]}
            self.assertEqual(serve.verify_files(model, Path(root)),
                             {"m/a.gguf": "ok", "m/b.gguf": "mismatch", "m/c.gguf": "missing"})


class ContainerTests(unittest.TestCase):
    def test_router_is_loopback_only_authenticated_and_read_only_on_models(self):
        args = serve.docker_args(REGISTRY, Path('/models-root'), Path('/state'))
        published = args[args.index('-p') + 1]
        self.assertTrue(published.startswith('127.0.0.1:'), published)
        self.assertIn('/models-root:' + serve.MOUNT + ':ro', args)
        self.assertIn('/state/api-key:/run/api-key:ro', args)
        self.assertIn('/state/models.ini:/run/models.ini:ro', args)
        self.assertEqual(args[args.index('--api-key-file') + 1], '/run/api-key')
        self.assertEqual(args[args.index('--models-max') + 1], '1')
        self.assertIn(REGISTRY['image'], args)
        self.assertIn('--pull', args)
        self.assertEqual(args[args.index('--pull') + 1], 'never')

    def test_the_cuda_kernel_cache_persists_across_starts(self):
        args = serve.docker_args(REGISTRY, Path('/models-root'), Path('/state'))
        self.assertIn('/state/nvcache:/root/.nv', args)
        self.assertIn("CUDA_CACHE_MAXSIZE=4294967296", args)  # default cap would evict kernels across a 13-model roster

    def test_committed_registry_is_valid_and_pins_an_image_digest(self):
        registry = json.loads(serve.REGISTRY.read_text())
        self.assertRegex(registry['image'], r'^sha256:[0-9a-f]{64}$')
        with tempfile.TemporaryDirectory() as root:
            text, missing = serve.render_preset(registry, Path(root))
        self.assertEqual(set(missing), set(registry['models']))
        for name, model in registry['models'].items():
            self.assertEqual(len(model['sizes']), len(model['files']), name)
            self.assertEqual(len(model['sha256']), len(model['files']), name)
            for digest in model['sha256']:
                self.assertRegex(digest, r'^[0-9a-f]{64}$')


    def test_every_served_model_reports_prometheus_metrics(self):
        # the Factory dashboard's tokens per second (home-lab gflo-metrics.sh reads /metrics?model=LOADED); the router
        # itself answers /metrics only for a model, so the flag goes to every model through the preset's [*] section
        registry = json.loads(serve.REGISTRY.read_text())
        with tempfile.TemporaryDirectory() as root:
            text, _ = serve.render_preset(registry, Path(root))
        self.assertIn('metrics = true', text.split('[*]')[1].split('\n\n[')[0])


class FitTests(unittest.TestCase):
    """`fit` only adjusts options nobody set: with a layer count, llama.cpp gives up fitting and a model larger than the
    VRAM spills into shared memory (gpt-oss-120b read prompts at 82 tokens/s and answered no QA item, 2026-12-10)."""

    def render(self, args):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'm.gguf').write_bytes(b'GGUF')
            return serve.render_preset({'defaults': {'n-gpu-layers': 99, 'fit': 'off'},
                                        'models': {'m': {'files': ['m.gguf'], 'args': args}}}, root)[0]

    def test_fit_with_an_inherited_or_own_layer_count_is_refused(self):
        for args in ({'fit': 'on'}, {'fit': 'on', 'n-gpu-layers': 40}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.render(args)

    def test_fit_with_automatic_layers_is_written(self):
        self.assertIn('n-gpu-layers = auto', self.render({'fit': 'on', 'n-gpu-layers': 'auto'}))

    def test_a_model_without_fit_keeps_the_shared_layer_count(self):
        self.assertNotIn('auto', self.render({'c': 4096}))

    def test_the_committed_registry_renders_with_every_model_present(self):
        registry = json.loads(serve.REGISTRY.read_text())
        for model in registry['models'].values():
            model.pop('sizes')
        with tempfile.TemporaryDirectory() as root:
            for model in registry['models'].values():
                for name in model['files']:
                    (Path(root) / name).parent.mkdir(parents=True, exist_ok=True)
                    (Path(root) / name).write_bytes(b'GGUF')
            text, missing = serve.render_preset(registry, root)
        self.assertEqual(missing, {})
        self.assertIn('[gpt-oss-120b]', text)


class ReloadTests(unittest.TestCase):
    def reload(self, current):
        with tempfile.TemporaryDirectory() as state:
            state = Path(state)
            (state / 'models.ini').write_text('old')
            inode = (state / 'models.ini').stat().st_ino
            with mock.patch.object(serve, 'STATE', state), mock.patch.object(serve, 'ROOT', state), \
                    mock.patch.object(serve, 'inspect', return_value=current), mock.patch.object(serve, 'docker') as docker, \
                    mock.patch.object(serve, 'get'), mock.patch.object(serve, 'status'):
                try:
                    serve.reload()
                finally:
                    calls = [c.args for c in docker.call_args_list]
                    text = (state / 'models.ini').read_text()
                    same = (state / 'models.ini').stat().st_ino == inode
        return calls, text, same

    def container(self, **changes):
        image = json.loads(serve.REGISTRY.read_text())['image']
        return dict({'Image': image, 'Config': {'Image': image, 'Labels': {'gflo.owner': 'router'}}}, **changes)

    def test_reload_rewrites_the_mounted_preset_and_restarts_without_removing(self):
        calls, text, same = self.reload(self.container())
        self.assertEqual(calls, [('restart', serve.NAME)])
        self.assertTrue(text.startswith('version = 1'))
        self.assertTrue(same)  # a single-file bind mount follows the inode: a replaced file would not be seen

    def test_reload_refuses_a_missing_foreign_or_differently_imaged_container(self):
        foreign = self.container(Config={'Image': 'x', 'Labels': {}})
        for current in (None, foreign, self.container(Image='sha256:' + 'b' * 64)):
            with self.subTest(current=current), self.assertRaises(RuntimeError):
                self.reload(current)


if __name__ == '__main__':
    unittest.main()
