"""Qwen-Image-2.1 Uncensored Omni (quantized GGUF) through Diffusers, loaded for a lease and unloaded before it ends.

Imported only inside the image (torch, diffusers, gguf, peft); service.py and its tests never import it. The pipeline is
built when the first image of a lease needs it and dropped by `unload` before the GPU lease is released, so the router
and the benchmark get their VRAM back. Load: model card "Usage with Diffusers" (GGUF).
"""
import gc
import io
from pathlib import Path


class Generator:
    def __init__(self, presets, models_dir):
        self.model, self.root = presets['model'], Path(models_dir)
        self.pipe = None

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

    def generate(self, job, preset, check):
        """PNG bytes. `check` raises when the GPU lease was lost (called every denoising step)."""
        import torch
        if self.pipe is None:
            self._load()
        pipe = self.pipe
        if preset['turbo']:
            pipe.set_adapters(['turbo'], [1.0])
            pipe.scheduler = self._turbo_scheduler
        else:
            pipe.set_adapters(['turbo'], [0.0])
            pipe.scheduler = self._standard_scheduler
        width, height = (int(n) for n in job['size'].split('x'))

        def on_step(_pipe, _step, _timestep, kwargs):
            check()
            return kwargs

        result = pipe(prompt=job['prompt'], negative_prompt=' ', width=width, height=height,
                      num_inference_steps=preset['steps'], true_cfg_scale=float(preset['cfg']), use_kv_cache=True,
                      generator=torch.Generator('cpu').manual_seed(job['seed']), callback_on_step_end=on_step)
        buffer = io.BytesIO()
        result.images[0].save(buffer, format='PNG')
        return buffer.getvalue()

    def unload(self):
        self.pipe = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
