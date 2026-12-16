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

## Update 2026-12-11: safe points between model calls, time slices (unit 28c)

Observed: item-level checkpoints were too coarse. A features task in the model gate held the GPU about 40 minutes, so a
factory question (control-plane#5) waited 14 minutes and could have waited the whole task (the first assumption above
did not hold). The owner asked for switching between GPU tasks "little by little" instead of minutes or hours.

Two ways were weighed (owner's choice 2026-12-11: "let's do B - and we could be back to A after I migrate from wsl to
real linux installation"):

- **A. Transparent freeze**: NVIDIA `cuda-checkpoint` suspends any CUDA process, moves its VRAM to host memory and
  back. Works for programs that cannot be changed, but costs tens of seconds per 32 GB each way, needs RAM the rig
  lacks when a 36 GB model is resident (54 GB total), and needs the native Linux driver: the rig runs the GPU under WSL2
  (kernel 6.6 microsoft-standard-WSL2), where it is not available. Revisit after the move to native Linux, as a layer
  under B for GPU programs without safe points.
- **B. Cooperative safe points (chosen)**: every GPU job type gives the GPU away at points where its state lives in its
  own process, not in VRAM. For LLM work that is between any two model calls: the conversation is the job's state, the
  router reloads a model in 5-6 s (router log, 2026-12-11) and rebuilds the prompt cache from the resent text. For image
  generation (28d) it will be between images or diffusion steps.

What changed:

- `gflo/gpu_turn.py` `safe_point()` runs before every model call made through `ModelWorker.request` (coder, reviewer,
  researcher, planner, documents, ensemble), and explicitly in rolebench's preflight and the serving-speed probe
  (outside its timed requests). Fast path: the job holds the GPU and nobody waits → only the state file is read.
  Otherwise `gpu-lease checkpoint`, which now also waits when another process of the same job already gave the GPU away.
- **Time slices**: equal-class holders take turns; after `GPU_LEASE_SLICE` seconds (default 1200) a holder gives way to
  an equal waiter at its next safe point and goes behind it. A stricter waiter never waits for the slice, and the
  holder it interrupted keeps its place.
- **Pauses are not the job's time**: each pause is logged (`pauses.jsonl` in the lease directory, per lease id) and
  subtracted: benchmark rows get `elapsed_s` without the pause and `paused_s` when paused (rolebench QA, researcher and
  orchestrator items, `drive.py` tasks); the coder's 30-minute attempt budget and `drive.py`'s task limit are extended
  by the pauses. Not subtracted: the rebuilt prompt cache after a pause (seconds); analyses can leave out rows with
  `paused_s`.
- Covered model-call paths: everything through `ModelWorker.request`, the mini-swe-agent coder (its model's `query` is
  wrapped), rolebench's preflight, the speed probe.
- Not covered: Harbor (public suites) runs its own agent, so it still gives way only between tasks. A nested lease (a
  `gpu-lease run` inside a leased job; none exists today) gives way only when it ends: its holder cannot yield while
  it runs.
- Review fixes (independent QA of 71dea77, FAIL → repaired): a pause is logged as open before the checkpoint and closed
  after, so a parent (drive.py) counts it while it lasts and measures before any kill; overlapping pauses count once;
  an open pause of a dead process counts nothing; a holder interrupted by a stricter request keeps the slice it had
  used; a lost lease is reported. Known small biases: while someone waits but nothing is due, each model call costs a
  checkpoint process (well under 0.5 s, counted as the job's time); the first call after a pause pays the model reload
  and prompt rebuild (rows with `paused_s` can be left out; summaries do not yet). The pause log gets two short lines (about 250 bytes) for
  every safe point that misses the fast path (every model call while someone waits); drive.py rereads it every 60 s.
  Timeout rows from drive.py leave the interruption cleanup (up to about 2 min) out of `elapsed_s`, unlike rows before
  2026-12-11. The mini-swe-agent coder's own 30-minute wall limit is not extended by pauses (opt-in worker).
- Second QA pass (ed61756): PASS; its low findings fixed after: the close record is written even when the wait is
  interrupted, open pauses carry the process start time (a reused pid does not keep one open), a reaped lease makes
  `checkpoint` exit 75 and the job stops asking.

Expected wait for a factory question behind a benchmark: one model call plus a model reload (seconds to about two
minutes), instead of up to a whole task.

## Update 2026-12-11 (later): idle during CPU-only work (unit 28f)

Seen live: a factory build waited behind job 160, which held the batch lease for 8+ minutes while running a test suite
(no GPU use, no model call, so no safe point). Now a job marks its lease idle before CPU-only work (the model's shell
commands, acceptance runs, the base suite at task setup): a request with a stronger claim (stricter class, or equal
class with the holder's slice used up) is granted the GPU by its own poll while the holder is idle; the holder keeps its
place in line (and its used slice), keeps working on the CPU, and waits at its next safe point, which otherwise clears
the mark before the model call. Its `run` wrapper takes the turn back when it comes. A one-off "give way at the start of
CPU work" was rejected: the request usually arrives during the work, not before it. Not covered: environment
preparation (`gflo/prepare.py`) and Harbor jobs.

## Update 2026-12-12: media leases are live (units 28c, 28d)

The router-unload hook (`ops/gpu/router_unload.py`) and the first media user, the image service
([019](019-image-service.md)), ran on the rig: with the router holding 31.5 GB an image request took an `interactive` `media`
lease, the router unloaded (VRAM down to 1.8 GB), the image was made, the pipeline was dropped and the lease released
(2.4 GB used afterwards). The hook is set by the container that requests the lease (`GPU_LEASE_HOOK` in `ops/image/launch.py`):
the requester grants itself, so the hook runs in its process. A requester in a container needs the host pid namespace,
because the lease tracks waiters by pid. Not yet exercised live: an image request arriving while a benchmark job runs
(covered by `tests/test_image_service.py` with the real lease CLI: the image goes before a waiting factory run).

## Update 2026-12-12: review against lease practice (owner asked whether it is sound)

Kept: priority classes with FIFO and slices, process-bound and ttl leases, one locked state file, cooperative hand-over.
Changed (agent's decision, after the owner asked to fix what the review recommended): times count from boot instead
of the wall clock (WSL2 resyncs its clock after host sleep); a job whose lease was reaped asks again under its name and
class instead of continuing unleased (standard lease practice: a holder that lost its lease stops using the resource);
the pause log is trimmed. Still open: a single long model call cannot be interrupted, so an image can wait several
minutes (13:13 on 2026-12-12: 4.5 min). Bounding that needs aborting and redoing the call; measured first.

## Update 2026-12-14: lending an idle GPU; a relay for agents without safe points (unit 31)

Observed 2026-12-13/14: a hybrid factory build (control-plane#1) held its `factory` lease marked idle for more than 20
minutes while Codex planned or repaired on the cloud; two batch jobs waited behind it with the GPU unused. The idle mark
(unit 28f) only let a *stricter* class take the GPU. Two changes, decided by the agent under the owner's instruction to
improve the scheduler where the skills lab needs it (2026-12-13):

- **Lending.** An `llm` holder idle for `GPU_LEASE_LEND_AFTER` seconds (default 120; 0 = never) lends the GPU to the first
  waiting `llm` job, whatever its class. The lender keeps its place and its used slice and stays parked while idle (a
  parked waiter is never granted and does not make a holder due). Its next safe point clears the mark; the borrower is
  then due and gives way at its own next safe point, or at once when it is itself idle. So the lender waits at most one
  model call of the borrower (plus a model reload if the two use different models). Media leases (they hold VRAM of
  their own) and holders with nested leases never lend. A job that gave way and then marks itself idle is parked the
  same way until its next safe point.
- **Model relay** `ops/gpu/relay.py`: agents gflo cannot change (Pi, other Harbor agents running in task containers)
  call the router through a relay that runs inside their lease: a safe point before every forwarded call, `step_aside`
  after it. Harbor jobs through the relay therefore change hands between model calls, not only between tasks. The relay
  checks its own key (the router key never enters a container) and records each call's tokens, time and GPU wait.
Tests: `tests/test_gpu_lease.py` (Lending: 7 tests; 5/5 mutations killed), `tests/test_gpu_relay.py`.

Same day, first live loan check: the GPU sat idle 23 of 46 sampled minutes while others waited and no loan was
made. The first waiter by turn was a queue job started the day before on the old lease code, which never asks
for a loan, and lending went only to the first waiter. A loan now goes to the first waiter by turn among those
that asked within the last 30 s (`ASKED_WITHIN_S`; waiters poll every 2 s). A waiter that never records asking
(older code) or has gone silent can no longer hold the idle GPU back from the next one. The order of normal
grants is unchanged.

## Update 2026-12-15: vLLM

The model server is vLLM (one model, always resident, 93% of the VRAM); the llama.cpp router and `ops/gpu/router_unload.py` are gone. A media lease now makes the guard `ops/gpu/vllm_guard.py` stop the vLLM container; the hook `ops/gpu/media_hook.py` starts the image only once the server no longer answers. The guard queues an `interactive` LLM lease at once, so it is next when the image job releases, starts vLLM under it (about 3 min) and releases once vLLM answers; LLM callers wait their turn meanwhile. Sleep mode (faster) was not used: its endpoints need vLLM's dev mode, whose admin routes the API key does not cover. Operations: docs/operations.md, "Model server".

## 2026-12-17 · Bounded turns for waiting batch jobs

The owner requested fair access after overnight jobs repeatedly overtook
a ready trial. In reliability unit 77 the implementer chose these initial
parameters from a saturated single GPU replay. They remain tuning choices.

A polling, top-level batch LLM waiting five minutes may compete as factory
for a turn. Within eligible batch jobs, the earliest wait wins after charging
up to five minutes for recent service by job prefix. Service decays with a
15 minute half-life. The charge counts held or borrowed time, excluding
explicit idle phases. Splitting one job into repeated requests under the
same prefix retains its charge. Prefixes are scheduling hints, not identity.

During contention with an aged job the ordinary turn is at most five minutes
and the aged turn two minutes, subject to safe points and any shorter configured
slice. After the aged turn rotates or ends, another boost waits five minutes.
Interactive work retains precedence. Sleeping waiters, media and nested leases
do not qualify. A holder can keep working when nobody else is ready. This is
a sharing policy, not a deadline guarantee. A non-cooperating job or sustained
interactive traffic can still delay handoff. Setting the slice to zero disables
both rotation and aging.

The design borrows waiting-time priority from Slurm multifactor and queue
usage history from Kueue admission fair sharing. The single-device controller
uses its existing locked state and does not require either service.
