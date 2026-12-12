# gflo-image: Qwen-Image-2.1 through Diffusers (unit 28d). torch from the CUDA 12.8 wheels (the RTX 5090 is Blackwell, sm_120).
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_OFFLINE=1
RUN pip install torch --index-url https://download.pytorch.org/whl/cu128
RUN pip install torchvision --index-url https://download.pytorch.org/whl/cu128
RUN pip install "diffusers==0.43.0" transformers accelerate gguf peft safetensors sentencepiece pillow huggingface_hub spandrel
COPY service.py generator.py index.html presets.json /app/
COPY gpu/lease.py gpu/router_unload.py /opt/gpu/
WORKDIR /app
CMD ["python", "/app/service.py"]
