# Two factory modes: local autonomous and hybrid, one engine

Status: accepted direction, 2026-12-10. Decision maker: the user (direction and both modes, 2026-12-10); the engine shape, escalation rules and measures below are the agent's proposal. Amends the out-of-scope line of the [multi-model map](../../../.scratch/multimodel/map.md) ("cloud LLMs or paid inference"): cloud models are now in scope for the hybrid mode and for external baselines, and stay out of the local mode. Builds on [decision 003](003-role-based-multimodel-factory.md) (roles chosen by benchmark) and [decision 004](004-self-sufficient-homelab-factory.md) (guard ladder, unchanged for both modes).

## Choice

The factory has two modes that run the same engine (intake, intent, plan, steps, checks, review, delivery through the guard ladder). The modes differ only in which model fills each role slot and in the escalation rule.

**Local mode (autonomous, no cloud provider).** Every role is a local model chosen by the role benchmark.
- **Steps until they fit.** Hard requests are not escalated. The orchestrator splits them into steps until each step is small enough for the current local coder to finish. "Small enough" comes from measurement: the task sizes that model passes in the benchmark and in earlier factory runs.
- **Retries.** When a step fails, the engine splits it again, asks the researcher, or switches to the next-best model for that role. After a budget it parks the request with a precise question to the owner.
- **Skills and loops.** Role skills, the intent step and the produce–check loop live in the engine, not in a model.
- **Improves with new models.** A newly released model is a registry entry. The role benchmark and end-to-end requests measure it, and it takes a role only when it measurably wins there. Local mode is the factory and also a standing benchmark for new open models.

**Hybrid mode (frontier master, local volume).** A frontier model is the master. For now that is OpenAI's `gpt-6.1-sol` at medium effort through Codex CLI (`codex exec` on the user's ChatGPT login, run as the external baseline runs it). This is the user's choice of 2026-12-10, replacing the agent's proposal of Claude. The master slot is configuration, so it can change later without changing the engine. Hosted models may see the user's private repositories, in hybrid runs and baselines alike: the user allowed it on 2026-12-10 ("this repo is created by OpenAI and Claude already, so who cares"). Secrets never go to a hosted model. The master:
- it states the intent and acceptance;
- it decomposes the request;
- it decides after repeated local failure;
- it does the final review of changes above a risk threshold.

Local models do the volume: each step's coding, test runs, first-pass QA and lookups. The frontier model sees plans, diffs, check results and summaries, never whole transcripts. Every call goes through a per-request budget.

## Why

- The user wants infrastructure for autonomy that improves as open models improve (local mode), and a practical mode that is cheaper and more efficient than a frontier model alone (hybrid).
- One engine keeps both modes honest. The same requests run in local, hybrid and frontier-only form, so each mode's benefit is measured, not assumed.
- **Hybrid runs teach local mode.** The master's plans and decompositions from hybrid runs, kept with the outcome of each step, become examples and skills for the local orchestrator. This is distillation through skills, not weights. Hybrid runs on private repositories stay private: their transcripts stay on the rig or under `.gflo/`, as for local runs.

## Acceptance measures (to be met, not yet measured)

Each mode is measured on the end-to-end suite (unit 25 step 4, real requests with hidden acceptance), next to a frontier-only run of the same requests:

- **Hybrid** is worth keeping if it delivers at least as many accepted, hidden-test-passing changes as frontier-only, with less frontier spend. Spend is counted as frontier tokens or subscription usage per delivered change.
- **Local mode** is tracked by:
  - its delivery rate per GPU-hour, and the share of requests it parks;
  - the gap to hybrid and frontier-only. That gap should shrink as models are swapped in.
- **The cheap-cloud question** (user, 2026-12-10, Codex CLI `gpt-6-luna`) is answered by the external baseline. That baseline runs on the public gflo tasks and is scored with the same hidden tests (`ops/benchmark/codex_arm.sh`, job 129). If a cheap hosted model beats the best local coder there, the honest use of the rig narrows to privacy and unlimited volume. It may also be offered as a hybrid-mode executor for public code; that is the owner's choice.

## Remaining assumptions

- How fine a step must be for a local coder, and whether splitting more raises delivery or only raises integration failures, is unmeasured. The end-to-end suite and job 145 (role mix) are the first evidence.
- Frontier-only means the master model alone (Codex CLI with `gpt-6.1-sol`, headless) on the same request, with the same acceptance. Its cost depends on the user's plan, so it is reported in tokens as well as money.
- The guard ladder (decision 004) limits both modes equally: a hybrid master does not widen what a change may touch.
