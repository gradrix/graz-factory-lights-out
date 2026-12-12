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

## Not done / assumptions

- No login: anyone on the mesh can generate. The mesh is the owner's own devices; a login is a later step if that changes.
- The prompt and seed are not written to Immich metadata; the job log on the rig (`~/.local/state/gflo-image/data/jobs.jsonl`) keeps them.
- Image editing (the model supports it) is not offered.
- WSL: a game or another GPU user outside the lease can still collide with an image (018, assumptions).
