# 019: Image service on the rig, internal only, top GPU priority

Status: accepted direction 2026-12-12 (owner asked for it; the choices below are the agent's, the owner can overrule
any of them). Originating unit: [28d](../../../.scratch/multimodel/delivery/28-gpu-scheduler.md). Builds on
[018](018-gpu-scheduler.md).

## Request (owner, 2026-12-12)

A service in the pipeline that makes photos with `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized` and uploads them
straight into an Immich album. An image request takes the GPU at top priority: factory work and benchmarks wait while an
image is made. Reachable from inside the network only. A simple page to generate with that one model.

## Choice

- **Name: `https://image.ts.vpn.lmgx.site`**, the existing mesh route path (product decision 007; `ops/controller/route.sh`
  with its DNS record, Caddy route, health checks and automatic revert). The `ts.vpn` names resolve only on the mesh, so
  the name itself is the boundary; the service also binds the rig's mesh address only (never all interfaces) and checks
  the `Host` and `Origin` headers, so a web page on another site cannot drive it from a browser that is on the mesh.
  Rejected: `image.apps.ts.vpn.lmgx.site` (a second naming scheme with no mechanism behind it) and a blocked
  `image.apps.lmgx.site` (that zone is the public entry on azure-vm; hiding one name there needs new access-control
  machinery, and a mistake exposes an uncensored generator to the internet).
- **Priority: an `interactive` lease of kind `media`** (018). Interactive is the strictest class: a benchmark gives way at
  its next safe point (between model calls), a factory run waits, nothing is killed. The grant's hook
  (`ops/gpu/router_unload.py`, unit 28c) unloads the router's model and fails the grant when VRAM cannot be known free; the
  router reloads on the next LLM request. The service holds the lease while its queued images are made, drops the pipeline,
  releases the GPU, and only then uploads: a slow Immich never holds the GPU. A lease that cannot be renewed stops the job.
- **Model files: GGUF Q8_0** (7.7 GB; the card's benchmark puts GGUF builds within about one point of BF16) with base
  text encoder and VAE from `Qwen/Qwen-Image-2.1`, through Diffusers `QwenImage21Pipeline` with CPU offload (the 17 GB text
  encoder and the transformer take turns on the GPU). Two presets: *fast* (the 4-step Turbo LoRA from the same repository,
  CFG 1.0) and *quality* (35 steps, CFG 5.0, negative prompt a single space), as the model card recommends. The 8-step LoRA
  lives in another repository and is not used.
- **Where it runs: its own container `gflo-image`, not `ops/apps/serve.py`.** That path builds generated code in a sandbox
  without GPU, secrets or more than 1 GB; this service is owner-installed code that needs all three. Like the router it runs
  from a committed snapshot (`ops/image/install.sh`). It uses the host's pid namespace (the lease tracks waiters by pid) and
  network (its hook reaches the router on 127.0.0.1), runs as the rig user, read-only, every capability dropped.
- **Immich:** an API key with `asset.upload`, `album.create`, `album.read`, `albumAsset.create`, and `asset.delete` (the page's Delete moves the photo to Immich's trash, then removes the local copy and the entry; nothing is removed if Immich refuses), kept by the owner in
  `~/.local/state/gflo-image/immich.env` (mode 600) on the rig; the album ("Generated" unless set) is created on the first
  photo. A failed upload keeps the photo and shows a retry button.

## Added 2026-12-12: editing, 4K upscale, descriptions

- **Image editing (image + text to image)** uses the same Omni model: the model card documents `image=[reference]` editing with the
  same weights (uncensored, no extra download). Measured on the rig: a mug edited green in 16 s, the rest of the scene unchanged.
- **4K upscale: Real-ESRGAN x4plus** (BSD-3-Clause, weights from `Comfy-Org/Real-ESRGAN`, sha256 pinned) loaded with `spandrel` in
  plain PyTorch, tiled, then resized to a 3840 px long edge; 3 s for a 1152x768 image. Visible gain in fur and edge detail, slight
  halos on high-contrast edges. **SeedVR2** (ByteDance, Apache-2.0, 3B and 7B, GGUF builds exist) is the community's best open
  upscaler but `diffusers` 0.43 has no pipeline for it: it needs its own runtime (the ComfyUI node's CLI or the research repo), so
  it is the next step if Real-ESRGAN's halos matter, not part of this one.
- **Description:** prompt, then model and settings, set through the Immich API (`asset.update`) and embedded in the PNG as a
  fallback that also travels with the file.
- **Models looked at for later** (Hugging Face API and community lists, 2026-12-12; "uncensored" labels are community-reported, check
  each model card's licence): Qwen-Image-2.1 variants (`AtomicChat/Qwen-Image-2.1-Turbo-Uncensored-GGUF`, `Noctaluna/Noct-Q-Uncensored-Qwen-Image-2.1`),
  `Tongyi-MAI/Z-Image-Turbo` (diffusers, Apache-2.0 per one guide, 12-16 GB), FLUX.2 klein / FLUX 3 klein (fast, edit-capable, with an
  uncensored text encoder `AtomicChat/FLUX-3-Image-Klein-TE-Uncensored-GGUF`), Krea2 NSFW fine-tunes, `Qwen-Image-Edit-2511` (+ Lightning 4-step)
  as a dedicated editor. The service has one model today; a second one means a second pipeline class in `generator.py` and a model
  choice in the presets, nothing else.

## Added 2026-12-12 (later): model registry, upscale as an option, why not ComfyUI

- **Model registry** (`presets.json` `models`, loader per `family` in `generator.py`): Qwen Omni (kept as default), Z-Image-Turbo,
  Z-Image base, FLUX.2 klein 4B. All load through Diffusers 0.43 (`ZImagePipeline`, `Flux2KleinPipeline`, `QwenImage21Pipeline`), so
  the service gained about 40 lines for three models. Settings come from each model card (Z-Image-Turbo 9 steps CFG 0; Z-Image 30 steps
  CFG 4 with a negative prompt; klein 4 steps CFG 1); the page overrides steps, CFG and negative prompt per job; sizes up to 2048x2048 are
  allowed per model by `max_pixels` (Qwen 2.4 MP, the others 4.2 MP). Z-Image and klein sit fully on the GPU (19 GB and 15 GB);
  Qwen needs CPU offload. One model is held at a time.
- **Not added** (looked at, 2026-12-12): `Qwen-Image-Edit-2511` (the Omni model and klein already edit; the repository is 57 GB),
  FLUX.2 klein 9B (gated, non-commercial licence), Krea2 and community "uncensored" fine-tunes (unverified claims, licences differ;
  each is one registry entry plus a download when wanted), SeedVR2 (see above: needs its own runtime).
- **Upscale is an option of any job**: `upscale: {target}` with targets 2560, 3840, 5120, 7680 px (long edge), a second x4 pass when
  the target is more than 4x the source. Measured: 1024 to 4096 in 1 to 2 s; 7680x7680 works (53 MB PNG). Required fix found live:
  with Z-Image resident (19 GB) beside Real-ESRGAN the GPU thrashed (60 s instead of 1 s, 38 GB "allocated" on a 32 GB card), so the image
  model is freed before the upscaler runs.
- **Measured and rejected: a Z-Image-Turbo "detail pass"** (tiled 1024 px img2img over the upscaled image, overlap 128, blended) at
  strength 0.25 and 0.5 made fur softer and more painterly than plain Real-ESRGAN, so it was removed. A better upscaler (SeedVR2) is the
  route to more real detail, not a second diffusion pass at low strength.
- **Why not ComfyUI, InvokeAI or another existing app** (asked 2026-12-12; the web search was thin, so this rests on what the service
  has to do): they cover generation, editing and upscaling, but the parts that make this service are the ones they lack: the GPU lease
  with the router unloaded first and top priority, Immich upload with description and delete, mesh-only binding with Host and Origin
  checks, and a small persistent job log. ComfyUI would add a node graph protocol, custom nodes (arbitrary code from the internet that
  needs network access) and a second process to supervise; adding a model here costs a registry entry. Revisit if we need ControlNet,
  LoRA stacks or video: then ComfyUI becomes a backend behind this same front door, not a replacement.

## Added 2026-12-12 (night): SeedVR2, community LoRAs and a community fine-tune

Asked: "SeedVR2 and the other frontier things for the 5090, NSFW first, custom non-official weights too".

- **SeedVR2** is the upscaler the earlier detail-pass experiment pointed at. It has no Diffusers pipeline, so it runs as the numz
  standalone CLI (Apache-2.0, 3000 stars), pinned to a commit with the tarball hash checked at build, as a child process of the generator:
  the lease check can kill it, and its dependencies (einops, omegaconf, rotary_embedding_torch, opencv-headless) stay out of the service
  process. Weights are the fp16 files with the CLI registry's sha256. Measured: it adds real detail where Real-ESRGAN is waxy; 3B in 76 s
  (4K), 7B sharp in 254 s (5K). Capped at 5120 px per job (8K not tried; the VAE is tiled).
- **Community weights, two routes.** (1) LoRAs, safetensors only, hash-pinned, weights per job: three for Z-Image-Turbo. (2) One full
  fine-tune, BEYOND REALITY Z-Image 3.0, loaded as a single-file transformer on the Z-Image-Turbo parts (Diffusers has the converter).
  Nothing is `pickle`-based, so a bad file cannot execute code on load. Not verified: any "uncensored" claim (the cards are the only source),
  licences (two cards say "unknown" or "other"; PornMaster's Civitai terms forbid selling). Fine for a private mesh-only service; revisit
  before anything is shared.
- **Added later (2026-12-14)**: `zit-nsfw-v2` (tewea bf16; the lesliemore GGUF is only its Q8 conversion, so the original is used).
- **Not added**: AtomicChat FLUX.2 klein
  "uncensored" GGUFs (a base architecture the Flux2Klein pipeline may not load) and the klein 9B models (diroverflo NSFW LoRA, wikeeyang True V2: they need the gated non-commercial 9B base, not the 4B we run); each would be a registry entry plus a hash if
  wanted. Qwen LoRAs: no format check done against Qwen-Image-2.1.
- Found while testing: the NSFW MASTER file failed to load until `alpha` tensors were folded (fixed in `Generator.lora_state`).

## Not done / assumptions

- No login: anyone on the mesh can generate. The mesh is the owner's own devices; a login is a later step if that changes.
- The prompt and seed are not written to Immich metadata; the job log on the rig (`~/.local/state/gflo-image/data/jobs.jsonl`) keeps them.
- WSL: a game or another GPU user outside the lease can still collide with an image (018, assumptions).

## Update 2026-12-15: vLLM

The model server is vLLM (one model, always resident, 93% of the VRAM); the llama.cpp router and `ops/gpu/router_unload.py` are gone. A media lease now makes the guard `ops/gpu/vllm_guard.py` stop the vLLM container; the hook `ops/gpu/media_hook.py` starts the image only once the server no longer answers. The guard queues an `interactive` LLM lease at once, so it is next when the image job releases, starts vLLM under it (about 3 min) and releases once vLLM answers; LLM callers wait their turn meanwhile. Sleep mode (faster) was not used: its endpoints need vLLM's dev mode, whose admin routes the API key does not cover. Operations: docs/operations.md, "Model server".
