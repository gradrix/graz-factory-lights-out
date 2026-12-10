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

## Stages v2 (2026-12-10, unit 25)

The user asked whether the suites are enough to judge the roles and the factory (2026-12-10) and then for all six
improvements as a plan that runs and adapts by itself ("make an executable plan which you automatically follow").
Decision maker: the agent, under that request. Changes to the design above:

- **Uncertainty and cuts**: `ops/benchmark/standings.py` scores every item per model (mean over repeats), reports a 90%
  paired bootstrap interval, and names the models that advance: the leader and every model not shown worse at 90%, capped
  per stage. A malformed QA verdict counts as wrong (the factory cannot use it). Models with under 90% of items scored are
  not compared but listed for a rerun. This replaces "one repeat of any cell within one item of the leader".
- **Output and sampling arms**: QA verdicts may be held to a JSON schema by the server's grammar (config `constrained`,
  `gflo/review.py` `review_schema`); every role may use the publisher's sampling (config `"sampling": "recommended"` with
  a `seed`, values per model in the registry, `gflo/worker.py` `with_sampling`). Both are arms, adopted per role only on
  measured evidence. Screen evidence for the output arm: most malformed QA verdicts were schema errors (gpt-oss-20b
  61/70, nemotron 29, gemma 18), not wrong judgements.
- **Tier B in practice**: gpt-oss-120b, qwen3-coder-next and haru-122b were downloaded on 2026-12-08 but never registered,
  so the first screen left them out. They are registered (`fit: on`, experts spill to RAM) and screened in stage 1.
- **Runner**: stages run as jobs in a rig queue (`ops/rig_queue.sh`, jobs `ops/benchmark/jobs/u25/`); each job holds its
  own gate and later jobs skip when it failed. The issue loop's `yield` flag lets factory questions in between models.
- **Coverage still to build** (stage 2 onward): coder suite to about 40 items with web/JS and Ansible work, orchestrator
  scored on plan quality end to end, harder researcher items, and an end-to-end suite of 15-20 real requests that decides
  whether the factory works as a whole.

## Scoring corrections (2026-12-10, unit 25 audit and dig-deeper)

Two independent reviews (a validity audit of each role's score, and a dig-deeper diagnosis of the process) found that
the role screens could drop clearly weaker models but could not pick a winner, and that several cuts were decided by
scoring rules rather than by the models: model and config errors were dropped as "unscored" (51 rows, all model or
config faults), ties were cut by name, QA weighted false accepts like false rejects, the coder score credited work the
factory had not delivered, and gates used fixed thresholds inside the noise. All are corrected in `standings.py` and the
unit 25 jobs (operations: "Scoring rules after the unit 25 validity audit"). Decision maker: the agent, after the user
asked for meaningful tests and a review of the process (2026-12-10). The weights (false accept 2x, orchestrator file F2
plus function recall) are judgement, to be replaced by whatever predicts end-to-end delivery once stage 4 measures it.
The root cause the diagnosis found: the scoring code was reviewed and tested, while the machinery around it (gates, job
scripts, alarms, model lists, per-model config, the choice of metric) was not, and missing data turned into neutral
values. Since then gates and alarms ship with tests that show them failing on bad input.
