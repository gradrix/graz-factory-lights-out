# One priority GPU scheduler for every GPU user on the rig

Status: accepted direction, 2026-12-11. Decision maker: the user chose the direction ("priority gpu scheduler ... if
only benchmark is scheduled it runs till some other task such as factory question or image gen step is requested ...
the factory itself should be able to request image gen or even factory on itself"); the mechanism below is the
agent's. Originating unit: [28 GPU scheduler](../../../.scratch/multimodel/delivery/28-gpu-scheduler.md).

## Problem

The rig has one 32 GB GPU. Until now only the benchmark queue (`ops/rig_queue.sh`) took turns, and it was not a lock:
the factory, a future image-generation container or a game could take VRAM at any time, and the llama.cpp router keeps
its last model resident. The only priority was a file (`~/rolebench/queue/yield`) the issue loop wrote.

## Choice

Every GPU user holds a **lease** from one tool on the rig, `gpu-lease` (`ops/gpu/lease.py`):

- **Classes**, strictest first: `interactive` (the owner asked now: an image, a chat), `factory` (a factory question or
  run, including ones the factory asked for itself), `batch` (benchmarks). Within a class, first come first served.
- **One holder at a time.** A request waits until no lease is held and it is first in line. Requests made by the
  holder's own process tree (`GPU_LEASE_ID` in the environment) are granted at once as nested leases, so a factory run
  can ask for an image step without deadlocking on itself.
- **Batch gives way at safe points.** Batch work calls `gpu-lease checkpoint` between items; when a stricter request
  waits, it releases, waits its turn, and continues. With only batch work queued, batch runs without pause. No
  killing: a cell is never cut mid-item.
- **Holders that vanish lose the lease**: a local holder when its process dies, a remote one (the factory on acer, over
  ssh) when it stops renewing within its TTL.
- **Freeing VRAM is the grant's job**: before a non-LLM lease (`--kind media`) starts, the grant runs a hook that
  unloads the router's model; the router reloads on the next LLM request.
- A request may not raise its class above the one it was asked from: work the factory requests runs as `factory`.

## Why this and not alternatives

- A scheduler daemon (or Slurm/Kubernetes GPU scheduling) adds a service to keep alive for one GPU and one user; a
  flock-guarded state file gives the same ordering with nothing running between requests.
- Preemptive killing would lose partial benchmark cells and needs resume logic everywhere; checkpoints between items
  cost at most one item of wait (minutes).

## Assumptions to check

- Item-level checkpoints keep an interactive wait under about 10 minutes (longest coder item today: about 8 minutes).
- The router's model can be unloaded on demand (`--models-max 1`; unload API checked in slice 28c).
- Games on the rig are outside the lease; the owner can `gpu-lease run --class interactive -- sleep` to hold the GPU.
