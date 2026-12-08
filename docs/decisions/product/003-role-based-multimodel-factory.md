# Role-based multi-model factory, chosen by a role benchmark

Status: accepted direction, 2026-12-08. Supersedes [maintenance mode](../architecture/016-maintenance-mode.md) (decision 016). Decision maker: the user ("i agree, do all of 3", 2026-12-08), on the agent's recommendation. Originating discovery: [run note 17](../../../.scratch/.sflo/17-multimodel-rethink/run.md); effort map: [multi-model factory](../../../.scratch/multimodel/map.md).

## Choice

Rethink GFLO around local models with roles (for example orchestrator, coder, researcher/tool caller, QA), chosen by measurement, in three steps:

1. **Role benchmark first.** Each role gets its own test suite with mechanical scoring. The benchmark runs every candidate model in every role, with and without a role skill (instructions such as the user's SFLO skills or public skill sets). It is model-agnostic: adding a new model is a registry entry and a rerun, so the project stays useful as models improve.
2. **Factory built around the results.** One resident model with role skills, or a model per role, whichever the benchmark supports; models switch through an existing engine (llama.cpp router mode or vLLM sleep mode), not a new one.
3. **Reuse GFLO parts where they fit** (sandbox, acceptance, mined tasks); remove the rest once the new path covers its jobs.

The user also stated (2026-12-08): GFLO's October results were a proof of concept and are not the baseline for the new design; useful context on the 5090 is far above 32K (the user ran Qwen3.8 above 500K).

## Evidence

From run note 17 (RTX 5090, WSL2, 2026-12-08):

- A model switch costs about 6 s to ready and 2.5 s to a first 256-token answer with llama.cpp (`-lm dio` plus a persistent CUDA kernel cache), or about 3.5 s sleep plus wake with vLLM. Staging the next model in a RAM disk adds nothing: the SSD with DirectIO is as fast.
- Qwen4-35B-A3B (Q4) decodes 145 tok/s, 225 with MTP; 512K context filled to 512,465 tokens was read in 64 s with a hidden fact retrieved. A 1M context starts but spills to system RAM through the Windows driver and runs about 65× slower.
- Only one current model fits in 32 GB VRAM at a time, so a per-role design pays a switch on every role change.

## Remaining assumptions

- Whether a per-role model beats one model with role skills is unmeasured; that is the benchmark's first question.
- Role suites written by the agent can favour some models; scoring must be mechanical where possible and judge-model scoring kept separate and labelled.
- Native Linux (a dual boot the user is considering) may change the numbers; WSL costs are listed in run note 17.
