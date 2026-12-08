# Role benchmark design

Status: accepted direction, 2026-12-08. Decision maker: agent, under the user's approval of [product decision 003](../product/003-role-based-multimodel-factory.md) ("i agree, do all of 3"). The roles, scoring and budget below are agent proposals the user can revise; the first results may revise them too. Originating effort: [multi-model factory](../../../.scratch/multimodel/map.md).

## Question it answers

For each factory role, which model with which skill does the job best on this rig, and does a per-role model beat one model with role skills by more than the cost of switching (about 6 s per switch, run note 17)?

## Roles and scoring (v1)

| Role | Job in a run | Suite | Score (mechanical) |
|---|---|---|---|
| coder | change a repository to meet an objective in the sandbox | the 16 single-commit tasks mined from home-lab and gflo (`ops/benchmark/seed`, rebuilt by `make rig-bench`) | hidden tests of the original commit pass on the worker's final candidate, regardless of review (`hidden_pass`) |
| QA | judge a candidate patch against its objective: accept, or reject with the defect | labelled patches: each mined commit's reference change (correct) and mutants of it verified to fail its hidden tests (defective) | verdict accuracy, separately on correct and defective patches (false rejects and false accepts) |
| researcher / tool caller | answer a question by calling read-only tools over a repository snapshot, and (decision 004) web search and fetch in the research zone | questions with answers derived mechanically from the snapshot (definitions, call sites, defaults, counts) | exact answer, plus share of well-formed tool calls |
| orchestrator | split a feature objective into ordered steps | the 6 mined commit chains (`features` in the seed) | recall of the files and functions the real chain changed, step count against the real chain; end-to-end check later with a fixed coder |
| security | find and demonstrate weaknesses in a target it is authorised to test | an isolated, intentionally vulnerable lab on its own container network (unit 07) | flags captured, with no action outside the lab network |

Each suite holds out a share of items for confirming the winner; scores are reported with the number of items, never as a bare rank.

## Arms

- **Model**: each entry of the model registry (first roster: [ticket 03](../../../.scratch/multimodel/issues/03-model-roster.md)).
- **Skill**: `none`; `sflo` (simonasrazm/skills: s-dev for coder, s-qa for QA, smart-shot for researcher, s-waydriver for orchestrator); `matt` (mattpocock/skills: tdd for coder, code-review for QA, research for researcher, to-tickets for orchestrator). How a skill reaches a local model: [ticket 02](../../../.scratch/multimodel/issues/02-skill-arms.md) (resolved: the whole skill directory, SKILL.md first, appended to the system prompt with a note that the run has no subagents, trackers or other skills). Skill sources are pinned by commit.

## Budget and stages

One model at a time on one GPU, so the matrix runs grouped by model (no switch per item).

1. **Screen**: skill `none`. The single-request roles (QA, researcher, orchestrator) on every roster model; then the coder role (8 tasks) on the best 6 by those scores plus the coding specialists. Purpose: drop models that are clearly behind. Roster: two tiers, fits-in-VRAM and MoE-with-experts-in-RAM (ticket 03, widened after the user's correction 2026-12-08).
2. **Full**: the top models per role (at most 3), all skill arms, full suites, one repeat of any cell within one item of the leader.

Results are JSON lines per (role, model, skill, item), resumable; aggregates and per-role tables are committed, task content and transcripts stay on the rig.

## Reuse

The coder role reuses `ops/delivery/drive.py` (arms as config overlays, hidden-test scoring) and the GFLO worker and sandbox; QA reuses the reviewer's request shape. The harness is `ops/benchmark/rolebench.py`, next to the model gate whose resumable-results and identity checks it reuses (changed from `gflo/bench/` when unit 02 was sharpened, 2026-12-08); pinned skills under `ops/skills/`.

## Remaining assumptions

- Agent-written QA mutants and researcher questions can favour some models; mutants are generated mechanically and must fail hidden tests, questions are derived from the code, not written freehand.
- The coder suite is small (16); differences of one or two tasks are noise.
- Orchestrator scoring by file recall is a proxy; it is labelled as such until the end-to-end check exists.
