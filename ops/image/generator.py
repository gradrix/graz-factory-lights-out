"""Qwen-Image-2.1 Uncensored Omni (quantized GGUF) through Diffusers, plus a Real-ESRGAN 4x upscaler, loaded for a lease and
unloaded before it ends. Modes: generate (text), edit (the same model with a reference image and an instruction), upscale.

Imported only inside the image (torch, diffusers, gguf, peft); service.py and its tests never import it. The pipeline is
built when the first image of a lease needs it and dropped by `unload` before the GPU lease is released, so the router
and the benchmark get their VRAM back. Load: model card "Usage with Diffusers" (GGUF).
"""
import gc
import io
from pathlib import Path


class Generator:
    def __init__(self, presets, models_dir):
        self.model, self.root, self.presets = presets['model'], Path(models_dir), presets
        self.pipe = None
        self.upscaler = None

    def _load(self):
        import torch
        from diffusers import (FlowMatchEulerDiscreteScheduler, GGUFQuantizationConfig, QwenImage21Pipeline,
                               QwenImage21Transformer2DModel)
        base = str(self.root / self.model['base'])
        transformer = QwenImage21Transformer2DModel.from_single_file(
            str(self.root / self.model['gguf']), quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16),
            config=base, subfolder='transformer', torch_dtype=torch.bfloat16, local_files_only=True)
        pipe = QwenImage21Pipeline.from_pretrained(base, transformer=transformer, torch_dtype=torch.bfloat16, local_files_only=True)
        pipe.load_lora_weights(str(self.root / self.model['turbo_lora']), adapter_name='turbo')
        pipe.enable_model_cpu_offload()  # the text encoder (about 17 GB) and the transformer take turns on the GPU
        pipe.set_progress_bar_config(disable=True)
        self._default_scheduler = pipe.scheduler.config
        self._turbo_scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config, shift_terminal=None)
        self._standard_scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config)
        self.pipe = pipe

    def generate(self, job, preset, check, source=None):
        """PNG bytes. `check` raises when the GPU lease was lost (called every denoising step or tile)."""
        if job.get('mode') == 'upscale':
            return self._upscale(source, check)
        import torch
        from PIL import Image
        if self.pipe is None:
            self._load()
        pipe = self.pipe
        if preset['turbo']:
            pipe.set_adapters(['turbo'], [1.0])
            pipe.scheduler = self._turbo_scheduler
        else:
            pipe.set_adapters(['turbo'], [0.0])
            pipe.scheduler = self._standard_scheduler

        def on_step(_pipe, _step, _timestep, kwargs):
            check()
            return kwargs

        options = dict(prompt=job['prompt'], negative_prompt=' ', num_inference_steps=preset['steps'], true_cfg_scale=float(preset['cfg']),
                       use_kv_cache=True, generator=torch.Generator('cpu').manual_seed(job['seed']), callback_on_step_end=on_step)
        if job.get('mode') == 'edit':  # the output keeps the reference's aspect ratio at about edit_resolution squared pixels
            reference = Image.open(io.BytesIO(source)).convert('RGBA')
            options.update(image=[reference], output_resolution=int(self.presets.get('edit_resolution', 1024)))
        else:
            width, height = (int(n) for n in job['size'].split('x'))
            options.update(width=width, height=height)
        buffer = io.BytesIO()
        pipe(**options).images[0].save(buffer, format='PNG')
        return buffer.getvalue()

    def _upscale(self, source, check, tile=384, pad=24, scale=4):
        """Real-ESRGAN x4plus in overlapping tiles on the GPU, then resized so the long edge is target_long_edge."""
        import numpy as np
        import torch
        from PIL import Image
        up = self.presets['upscale']
        image = Image.open(io.BytesIO(source)).convert('RGB')
        if image.width * image.height > up['max_input_pixels']:
            raise ValueError(f'the source is {image.width}x{image.height}; at most {up["max_input_pixels"] // 10 ** 6} megapixels can be upscaled')
        if self.upscaler is None:
            from spandrel import ImageModelDescriptor, ModelLoader
            model = ModelLoader().load_from_file(str(self.root / up['weights']))
            assert isinstance(model, ImageModelDescriptor) and model.scale == scale
            self.upscaler = model.cuda().half().eval()
        x = torch.from_numpy(np.asarray(image).astype('float32') / 255).permute(2, 0, 1)[None]
        _, _, h, w = x.shape
        out = torch.zeros(1, 3, h * scale, w * scale)
        for y0 in range(0, h, tile):
            for x0 in range(0, w, tile):
                y1, x1 = min(y0 + tile, h), min(x0 + tile, w)
                ya, xa, yb, xb = max(y0 - pad, 0), max(x0 - pad, 0), min(y1 + pad, h), min(x1 + pad, w)
                with torch.inference_mode():
                    piece = self.upscaler(x[:, :, ya:yb, xa:xb].cuda().half()).float().clamp(0, 1).cpu()
                out[:, :, y0 * scale:y1 * scale, x0 * scale:x1 * scale] = piece[:, :, (y0 - ya) * scale:(y1 - ya) * scale, (x0 - xa) * scale:(x1 - xa) * scale]
                check()
        result = Image.fromarray((out[0].permute(1, 2, 0).numpy() * 255).round().astype('uint8'))
        factor = up['target_long_edge'] / max(result.size)
        if factor != 1:
            result = result.resize((round(result.width * factor), round(result.height * factor)), Image.LANCZOS)
        buffer = io.BytesIO()
        result.save(buffer, format='PNG')
        return buffer.getvalue()

    def unload(self):
        self.pipe = None
        self.upscaler = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
