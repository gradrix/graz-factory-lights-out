# gflo-image: Qwen-Image-2.1, Z-Image, FLUX.2 klein and SeedVR2 through Diffusers/torch (unit 28d). torch from the CUDA 12.8 wheels (the RTX 5090 is Blackwell, sm_120).
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_OFFLINE=1
RUN pip install torch --index-url https://download.pytorch.org/whl/cu128
RUN pip install torchvision --index-url https://download.pytorch.org/whl/cu128
RUN pip install "diffusers==0.43.0" transformers accelerate gguf peft safetensors sentencepiece pillow huggingface_hub spandrel
# SeedVR2 standalone CLI (numz/ComfyUI-SeedVR2_VideoUpscaler, Apache-2.0), pinned to a commit and its tarball hash; its weights come from the models volume
RUN pip install einops "omegaconf>=2.3.0" rotary_embedding_torch opencv-python-headless matplotlib psutil tqdm numpy
ADD --checksum=sha256:4539bb100acdab465d628285b6dec59a7c432b5e364145176c03564029c39bdd https://codeload.github.com/numz/ComfyUI-SeedVR2_VideoUpscaler/tar.gz/f7362118d67db1045f4374428a0f5c814c7d0b7a /tmp/seedvr2.tgz
RUN mkdir /opt/seedvr2 && tar -xzf /tmp/seedvr2.tgz -C /opt/seedvr2 --strip-components=1 && rm /tmp/seedvr2.tgz
COPY service.py generator.py index.html presets.json /app/
COPY gpu/lease.py gpu/router_unload.py /opt/gpu/
WORKDIR /app
CMD ["python", "/app/service.py"]
