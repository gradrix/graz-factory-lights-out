"""The image models and the upscaler, loaded for a lease and unloaded before it ends. Modes: generate (text), edit (a reference
image and an instruction), upscale. Families (presets.json `models`): qwen21 (Qwen-Image-2.1 GGUF with the Turbo LoRA, CPU
offload because the text encoder and transformer do not fit together), zimage (Z-Image Turbo and base, resident on the GPU),
flux2klein (FLUX.2 klein 4B, resident). Upscale: Real-ESRGAN x4plus in one or two passes to the chosen long edge. (A tiled
low-strength Z-Image-Turbo img2img "detail pass" was built and measured 2026-12-12: at 0.25 and 0.5 it made fur softer than plain
Real-ESRGAN, so it was removed; see decision 019.)

Imported only inside the image (torch, diffusers, gguf, peft); service.py and its tests never import it. One model is held at a
time: asking for another frees the first. `unload` drops everything before the GPU lease is released, so the router and the
benchmark get their VRAM back. Load code follows each model card's "Usage with Diffusers".
"""
import gc
import io
import sys
import time
from pathlib import Path


def log(message):
    print(f'generator: {message}', file=sys.stderr, flush=True)


def vram(label):
    import torch
    log(f'{label}: {torch.cuda.memory_allocated() / 2 ** 30:.1f} GB allocated, {torch.cuda.memory_reserved() / 2 ** 30:.1f} GB reserved')


def round16(value):
    return max(16, int(round(value / 16)) * 16)


class Generator:
    def __init__(self, presets, models_dir):
        self.presets, self.root = presets, Path(models_dir)
        self.name, self.pipe = None, None
        self.upscaler = None
        self.adapters = {}

    # ------------------------------------------------------------ loading
    def _free(self):
        self.name = self.pipe = None
        self.adapters = {}
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    def _load(self, name):
        if self.name == name and self.pipe is not None:
            return
        self._free()
        spec = self.presets['models'][name]
        import torch
        folder = self.root / spec['dir']
        if spec['family'] == 'qwen21':
            from diffusers import (FlowMatchEulerDiscreteScheduler, GGUFQuantizationConfig, QwenImage21Pipeline,
                                   QwenImage21Transformer2DModel)
            base = str(self.root / spec['base'])
            transformer = QwenImage21Transformer2DModel.from_single_file(
                str(self.root / spec['gguf']), quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16),
                config=base, subfolder='transformer', torch_dtype=torch.bfloat16, local_files_only=True)
            pipe = QwenImage21Pipeline.from_pretrained(base, transformer=transformer, torch_dtype=torch.bfloat16, local_files_only=True)
            pipe.load_lora_weights(str(self.root / spec['turbo_lora']), adapter_name='turbo')
            pipe.enable_model_cpu_offload()  # the text encoder (about 17 GB) and the transformer take turns on the GPU
            self._turbo_scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config, shift_terminal=None)
            self._standard_scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config)
        elif spec['family'] == 'zimage':
            from diffusers import ZImagePipeline, ZImageTransformer2DModel
            parts = {}
            if spec.get('transformer_file'):  # a community fine-tune: its single-file transformer on the base model's other parts
                base = str(self.root / self.presets['models'][spec['base']]['dir'])
                parts['transformer'] = ZImageTransformer2DModel.from_single_file(
                    str(folder / spec['transformer_file']), config=base, subfolder='transformer', torch_dtype=torch.bfloat16, local_files_only=True)
                folder = base
            pipe = ZImagePipeline.from_pretrained(str(folder), torch_dtype=torch.bfloat16, local_files_only=True, **parts).to('cuda')
        else:
            from diffusers import Flux2KleinPipeline
            pipe = Flux2KleinPipeline.from_pretrained(str(folder), torch_dtype=torch.bfloat16, local_files_only=True).to('cuda')
        pipe.set_progress_bar_config(disable=True)
        self.name, self.pipe = name, pipe
        vram(f'{name} loaded')

    # ------------------------------------------------------------ the three modes
    def generate(self, job, preset, check, source=None):
        """PNG bytes. `check` raises when the GPU lease was lost (called every denoising step or tile)."""
        if job.get('mode') == 'upscale':
            result = self._upscale(source, job['upscale'], check)
        else:
            result = self._draw(job, preset, check, source)
            if job.get('upscale'):
                result = self._upscale(result, job['upscale'], check)
        return result

    @staticmethod
    def lora_state(path):
        """(state dict without `.alpha` entries, alpha/rank). Community files (Kohya/ComfyUI style) carry alpha tensors the Diffusers
        loader refuses; one uniform alpha is folded into the adapter weight instead, mixed alphas are refused."""
        from safetensors.torch import load_file
        state = load_file(path)
        alphas = {float(v) for k, v in state.items() if k.endswith('.alpha')}
        ranks = {v.shape[0] for k, v in state.items() if 'lora_A' in k or 'lora_down' in k}
        state = {k: v for k, v in state.items() if not k.endswith('.alpha')}
        if not alphas:
            return state, 1.0
        if len(alphas) != 1 or len(ranks) != 1:
            raise ValueError(f'{Path(path).name}: mixed LoRA alpha or rank values are not supported')
        return state, alphas.pop() / ranks.pop()

    def _set_loras(self, pipe, chosen):
        """Community LoRAs (safetensors only, files fetched and hash-checked by launch.py): load each once per model load, then
        switch on the chosen ones at their weights and every other loaded one off."""
        loras = self.presets.get('loras', {})
        for item in chosen:
            if item['id'] not in self.adapters:
                state, factor = self.lora_state(str(self.root / 'loras' / item['id'] / loras[item['id']]['file']))
                pipe.load_lora_weights(state, adapter_name=item['id'].replace('-', '_'))
                self.adapters[item['id']] = factor
        if self.adapters:
            weights = {i['id']: i['scale'] for i in chosen}
            names = sorted(self.adapters)
            pipe.set_adapters([n.replace('-', '_') for n in names], [weights.get(n, 0.0) * self.adapters[n] for n in names])

    def _draw(self, job, preset, check, source):
        import torch
        from PIL import Image
        self._load(job['model'])
        spec, pipe = self.presets['models'][job['model']], self.pipe

        def on_step(_pipe, _step, _timestep, kwargs):
            check()
            return kwargs

        edit = job['mode'] == 'edit'
        options = dict(prompt=job['prompt'], num_inference_steps=job['steps'], generator=torch.Generator('cpu').manual_seed(job['seed']),
                       callback_on_step_end=on_step)
        reference = Image.open(io.BytesIO(source)).convert('RGBA' if spec['family'] == 'qwen21' else 'RGB') if edit else None
        if spec['family'] == 'qwen21':
            if preset.get('turbo'):
                pipe.set_adapters(['turbo'], [1.0])
                pipe.scheduler = self._turbo_scheduler
            else:
                pipe.set_adapters(['turbo'], [0.0])
                pipe.scheduler = self._standard_scheduler
            options.update(negative_prompt=job['negative'] or ' ', true_cfg_scale=float(job['cfg']), use_kv_cache=True)
            if edit:  # the output keeps the reference's aspect ratio at about edit_resolution squared pixels
                options.update(image=[reference], output_resolution=int(spec.get('edit_resolution', 1024)))
        else:
            self._set_loras(pipe, job.get('loras') or [])
            options.update(guidance_scale=float(job['cfg']))
            if spec['family'] == 'zimage' and job['negative'] and job['cfg'] > 1:
                options['negative_prompt'] = job['negative']
        if not (spec['family'] == 'qwen21' and edit):
            if edit:  # flux2klein: the reference's aspect ratio at about edit_resolution squared pixels
                area = int(spec.get('edit_resolution', 1024)) ** 2
                scale = (area / (reference.width * reference.height)) ** 0.5
                width, height = round16(reference.width * scale), round16(reference.height * scale)
                options['image'] = [reference]
            else:
                width, height = (int(n) for n in job['size'].split('x'))
            options.update(width=width, height=height)
        buffer = io.BytesIO()
        pipe(**options).images[0].save(buffer, format='PNG')
        return buffer.getvalue()

    # ------------------------------------------------------------ upscale
    def _esrgan(self, image, check, tile=384, pad=24, scale=4):
        """Real-ESRGAN x4plus over overlapping tiles on the GPU; the result is a uint8 array (a second pass can be 16k px wide)."""
        import numpy as np
        import torch
        if self.upscaler is None:
            from spandrel import ImageModelDescriptor, ModelLoader
            model = ModelLoader().load_from_file(str(self.root / self.presets['upscale']['weights']))
            assert isinstance(model, ImageModelDescriptor) and model.scale == scale
            self.upscaler = model.cuda().half().eval()
        x = torch.from_numpy(np.asarray(image.convert('RGB')).astype('float32') / 255).permute(2, 0, 1)[None]
        _, _, h, w = x.shape
        out = np.zeros((h * scale, w * scale, 3), dtype='uint8')
        for y0 in range(0, h, tile):
            for x0 in range(0, w, tile):
                y1, x1 = min(y0 + tile, h), min(x0 + tile, w)
                ya, xa, yb, xb = max(y0 - pad, 0), max(x0 - pad, 0), min(y1 + pad, h), min(x1 + pad, w)
                with torch.inference_mode():
                    piece = self.upscaler(x[:, :, ya:yb, xa:xb].cuda().half()).float().clamp(0, 1).cpu()
                piece = piece[0, :, (y0 - ya) * scale:(y1 - ya) * scale, (x0 - xa) * scale:(x1 - xa) * scale]
                out[y0 * scale:y1 * scale, x0 * scale:x1 * scale] = (piece.permute(1, 2, 0).numpy() * 255).round().astype('uint8')
                check()
        return out

    def _seedvr2(self, image, engine, target, check):
        """SeedVR2 (ByteDance, Apache-2.0; the pinned numz standalone CLI under /opt/seedvr2) as a child process, so a lost lease can kill it.
        Output: the image restored to `target` px on the long edge (short side scaled alike)."""
        import os
        import subprocess
        import tempfile
        up, small = self.presets['upscale'], min(image.size)
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR') or None) as tmp:
            source, result = Path(tmp) / 'in.png', Path(tmp) / 'out.png'
            image.save(source)
            command = [sys.executable, '/opt/seedvr2/inference_cli.py', str(source), '--output', str(result), '--output_format', 'png',
                       '--model_dir', str(self.root / up['seedvr2']['dir']), '--dit_model', up['engines'][engine]['dit'],
                       '--resolution', str(max(256, round(target * small / max(image.size)))), '--max_resolution', str(target),
                       '--batch_size', '1', '--color_correction', 'lab', '--attention_mode', 'sdpa',
                       '--vae_encode_tiled', '--vae_decode_tiled', '--blocks_to_swap', str(up['engines'][engine].get('blocks_to_swap', 0))]
            logfile = open(Path(tmp) / 'log.txt', 'wb')
            child = subprocess.Popen(command, cwd='/opt/seedvr2', stdout=logfile, stderr=subprocess.STDOUT)
            try:
                while child.poll() is None:
                    time.sleep(1)
                    check()
                logfile.close()
                output = (Path(tmp) / 'log.txt').read_text(errors='replace')
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
            if child.returncode != 0 or not result.exists():
                raise RuntimeError(f'SeedVR2 failed (exit {child.returncode}): {output[-600:]}')
            from PIL import Image
            return Image.open(result).convert('RGB')

    def _upscale(self, source, options, check):
        from PIL import Image
        up, target = self.presets['upscale'], options['target']
        image = Image.open(io.BytesIO(source)) if isinstance(source, bytes) else source
        image = image.convert('RGB')
        if image.width * image.height > up['max_input_pixels']:
            raise ValueError(f'the source is {image.width}x{image.height}; at most {up["max_input_pixels"] // 10 ** 6} megapixels can be upscaled')

        def fit(img, long_edge):
            factor = long_edge / max(img.size)
            return img if factor == 1 else img.resize((round16(img.width * factor), round16(img.height * factor)), Image.LANCZOS)

        self._free()  # the image model goes first: with it resident the upscaler thrashed (60 s instead of 3 s, 19 GB extra allocated)
        began = time.time()
        engine = options.get('engine') or up['default_engine']
        if engine != 'esrgan':
            self.upscaler = None
            self._free()
            result = fit(self._seedvr2(image, engine, target, check), target)
            log(f'{engine} to {result.width}x{result.height} in {time.time() - began:.0f}s')
            buffer = io.BytesIO()
            result.save(buffer, format='PNG')
            return buffer.getvalue()
        result = Image.fromarray(self._esrgan(image, check))
        log(f'Real-ESRGAN pass 1 to {result.width}x{result.height} in {time.time() - began:.0f}s')
        vram('after Real-ESRGAN')
        if max(image.size) * 4 < target:  # a second pass: x4 again from the first result resized to a quarter of the target
            result = Image.fromarray(self._esrgan(fit(result, max(target // 4, 256)), check))
        result = fit(result, target)
        buffer = io.BytesIO()
        result.save(buffer, format='PNG')
        return buffer.getvalue()

    def thumbnail(self, png, edge=640):
        from PIL import Image
        image = Image.open(io.BytesIO(png)).convert('RGB')
        image.thumbnail((edge, edge))
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', quality=85)
        return buffer.getvalue()

    def unload(self):
        self.upscaler = None
        self._free()
