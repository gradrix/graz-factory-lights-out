"""The image models and the upscaler, loaded for a lease and unloaded before it ends. Modes: generate (text), edit (a reference
image and an instruction), upscale. Families (presets.json `models`): qwen21 (Qwen-Image-2.1 GGUF with the Turbo LoRA, CPU
offload because the text encoder and transformer do not fit together), zimage (Z-Image Turbo and base, resident on the GPU),
flux2klein (FLUX.2 klein 4B, resident). Upscale: Real-ESRGAN x4plus in one or two passes to the chosen long edge, then
optionally a tiled low-strength Z-Image-Turbo img2img pass ("detail pass") that adds real detail the GAN cannot invent.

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
        self.refiner = None
        self.upscaler = None

    # ------------------------------------------------------------ loading
    def _free(self):
        self.name = self.pipe = self.refiner = None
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
        self.refiner = None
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
            from diffusers import ZImagePipeline
            pipe = ZImagePipeline.from_pretrained(str(folder), torch_dtype=torch.bfloat16, local_files_only=True).to('cuda')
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
            result = self._upscale(source, job['upscale'], job.get('prompt'), job['seed'], check)
        else:
            result = self._draw(job, preset, check, source)
            if job.get('upscale'):
                result = self._upscale(result, job['upscale'], job['prompt'] if job['mode'] == 'generate' else '', job['seed'], check)
        return result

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

    def _upscale(self, source, options, prompt, seed, check):
        from PIL import Image
        up, target = self.presets['upscale'], options['target']
        image = Image.open(io.BytesIO(source)) if isinstance(source, bytes) else source
        image = image.convert('RGB')
        if image.width * image.height > up['max_input_pixels']:
            raise ValueError(f'the source is {image.width}x{image.height}; at most {up["max_input_pixels"] // 10 ** 6} megapixels can be upscaled')

        def fit(img, long_edge):
            factor = long_edge / max(img.size)
            return img if factor == 1 else img.resize((round16(img.width * factor), round16(img.height * factor)), Image.LANCZOS)

        if self.pipe is not None:
            if options.get('refine') and self.name == up['refine']['model'] and self.refiner is None:
                from diffusers import ZImageImg2ImgPipeline  # the image model is the refiner: share its weights, load nothing more
                self.refiner = ZImageImg2ImgPipeline.from_pipe(self.pipe)
                self.refiner.set_progress_bar_config(disable=True)
            elif not (self.refiner is not None and self.name == up['refine']['model']):
                self._free()  # the upscaler (and a separate refiner) want the VRAM the image model used
        began = time.time()
        result = Image.fromarray(self._esrgan(image, check))
        log(f'Real-ESRGAN pass 1 to {result.width}x{result.height} in {time.time() - began:.0f}s')
        vram('after Real-ESRGAN')
        if max(image.size) * 4 < target:  # a second pass: x4 again from the first result resized to a quarter of the target
            result = Image.fromarray(self._esrgan(fit(result, max(target // 4, 256)), check))
        result = fit(result, target)
        if options.get('refine'):
            result = self._refine(result, options['refine'], prompt, seed, check)
        buffer = io.BytesIO()
        result.save(buffer, format='PNG')
        return buffer.getvalue()

    def _refine(self, image, strength, prompt, seed, check):
        """A tiled img2img pass at low strength over the upscaled image: each tile is redrawn a little by Z-Image-Turbo, tiles blend
        in their overlaps. The prompt of a generated image steers it; an edited or uploaded one gets a neutral photo prompt."""
        import numpy as np
        import torch
        cfg = self.presets['upscale']['refine']
        self.upscaler = None  # Real-ESRGAN is done; its VRAM goes to the refiner
        gc.collect()
        torch.cuda.empty_cache()
        if self.refiner is None:
            from diffusers import ZImageImg2ImgPipeline
            self.refiner = ZImageImg2ImgPipeline.from_pretrained(str(self.root / self.presets['models'][cfg['model']]['dir']),
                                                                 torch_dtype=torch.bfloat16, local_files_only=True).to('cuda')
            self.refiner.set_progress_bar_config(disable=True)
        vram('refiner ready')
        from PIL import Image
        width, height, tile, overlap = image.width, image.height, cfg['tile'], cfg['overlap']
        source = np.asarray(image.convert('RGB')).astype('float32')
        total, weight = np.zeros_like(source), np.zeros((height, width, 1), dtype='float32')

        def starts(size):
            if size <= tile:
                return [0]
            step = tile - overlap
            positions = list(range(0, size - tile, step)) + [size - tile]
            return positions

        def ramp(n, inner_start, inner_end):
            """1 across the tile, falling to near 0 over the overlap on the sides that touch another tile (not on the image edge)."""
            w = np.ones(n, dtype='float32')
            if inner_start:
                w[:overlap] = np.linspace(0.02, 1, overlap)
            if inner_end:
                w[-overlap:] = np.minimum(w[-overlap:], np.linspace(1, 0.02, overlap))
            return w

        began = time.time()
        for y0 in starts(height):
            for x0 in starts(width):
                th, tw = min(tile, height - y0), min(tile, width - x0)
                crop = Image.fromarray(source[y0:y0 + th, x0:x0 + tw].astype('uint8'))
                out = self.refiner(prompt=prompt or 'a sharp, highly detailed, high resolution photograph', image=crop, strength=strength,
                                   num_inference_steps=cfg['steps'], guidance_scale=0.0, height=th, width=tw,
                                   generator=torch.Generator('cpu').manual_seed(seed)).images[0]
                log(f'detail tile {x0},{y0} {tw}x{th} done at {time.time() - began:.0f}s, {torch.cuda.memory_allocated() / 2 ** 30:.1f} GB allocated')
                piece = np.asarray(out.convert('RGB')).astype('float32')
                feather = (ramp(th, y0 > 0, y0 + th < height)[:, None] * ramp(tw, x0 > 0, x0 + tw < width)[None, :])[..., None]
                total[y0:y0 + th, x0:x0 + tw] += piece * feather
                weight[y0:y0 + th, x0:x0 + tw] += feather
                check()
        return Image.fromarray((total / weight).round().clip(0, 255).astype('uint8'))

    def thumbnail(self, png, edge=640):
        from PIL import Image
        image = Image.open(io.BytesIO(png)).convert('RGB')
        image.thumbnail((edge, edge))
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', quality=85)
        return buffer.getvalue()

    def unload(self):
        self.refiner = None
        self.upscaler = None
        self._free()
