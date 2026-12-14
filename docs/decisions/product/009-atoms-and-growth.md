# 009: Atoms for the local coder, and a budget on code growth

- Status: accepted, 2026-12-13; trialled the same day (results below): atoms become the factory's loop
- Decision maker: owner. Asked whether the local coder fails because the factory hands it too much to chew on, whether
  "a more atom-based architecture" should be sought, and "go ahead, rewrite this … also think about code and
  complexity growing: how to fight with it or to live with it?"
- Refines: decision 003 (role-based factory), 006 (hybrid mode)

## Why

Measured on control-plane#1's 32 steps on 2026-12-13 (rig, `~/factory/changes/gradrix-control-plane-1`):

| | accepted (26) | failed (6) |
|---|---|---|
| attempts (median) | 1 | 3 |
| model turns | 24 | 105 |
| context per turn | 24k tokens | 44k tokens (max 98k) |

The failed steps were open-ended: "isolate the failures", "restore the test contracts", "validate the scenarios",
"find the dashboard's queries": diagnosis and unbounded scope, with no clear end. Their instructions sometimes
contradicted the acceptance (one asked for zero failures while the check tolerated six). Over 25 runs the app grew to
10,256 lines; Codex alone built the same request in 442 lines in 10 minutes. The local model generates at about
220 tokens per second; the time went into wandering, retries and repair rounds, not into generation.

## Choice

1. **The local coder gets atoms, not steps.** An atom (`gflo/atoms.py`) is one behaviour specified by a new failing
   pytest file that the planner writes; 1-3 files the coder may change and up to 3 to read, inlined in its prompt; a
   size estimate. Accepted when its test passes and the suite gains no failures; the test file may not change; no
   model review (the test is the specification). 2 attempts of at most 20 turns. A test that already passes means the
   behaviour exists: the atom counts as done. An atom not built leaves no test behind.
2. **Diagnosis and design belong to the strong model.** The planner (Codex in hybrid mode) reads the repository, runs
   its tests, finds causes and writes the atoms (`ops/factory/atoms.py plan`). What a test cannot specify (how a page
   looks, CI wiring) is listed as not covered and stays with the end-to-end test, the final check and the live
   exploration.
3. **Growth is a cost, measured and budgeted.**
   - Every atom carries `max_lines`; its actual size (`atoms.growth`: code and test lines added and removed) is
     recorded against it.
   - The planner is told to reuse, delete and replace before adding.
   - Context stays bounded by the atom, not the repository: the coder sees the atom's files, whatever the repository's
     size; only the planner reads the whole repository, with its own tools.
   - Living with growth: a large repository costs the planner time (finding files) and the suite time. Per attempt only
     the atom's test and the suite run; when the suite outgrows the check limit, test selection comes next.
   - Fighting growth: when a feature has failed repeatedly, start again from the last good state, and do not layer
     more code on top (carrying only accepted work). Tidy requests (behaviour pinned by tests, fewer lines) are a
     follow-up once atoms are measured.

## Trial and evidence

The first trial plans control-plane#1's open gaps (the goal of hybrid run 1797176011, which stopped after 2 hours
with 8 steps accepted) as atoms from the same commit e0e0edd, with the same planner (Codex `gpt-6.1-sol`) and the
same coder (`qwen4-35b`). Atom mode becomes the engine's default only if it accepts most atoms at the first attempt
and the result covers more acceptance criteria than the step-based run. Results go to the unit 30 notes.

## Trial results (2026-12-13, rig `~/atoms-trial`)

- **Codex plans, qwen4-35b codes atoms:** 8 atoms planned in 8 minutes (after a first plan showed that atoms need
  the planner's update of tests the behaviour supersedes, `update_tests`). 6 of 7 attempted atoms accepted at the
  first attempt (the first in 4 turns, 37 s of coder time), 17 minutes in all. The 7th failed on a single end-to-end
  test whose fake server the plan had not updated: a specification gap. Growth: code +409 −138, tests +323. The
  step-based hybrid runs on the same goal from the same commit took about 2 h and 1.5 h and both stopped.
- **qwen4-35b plans atoms:** same prompt and goal, as an agent that may explore the repository and must write a valid
  plan file: 2 attempts × 40 turns, no plan written; it began writing tests itself, broke test collection, and its
  context grew to 92k tokens. Planning is open-ended work, the shape this model fails at.

## Research (2026-12-13)

- Splitting reasoning from editing helps: a strong architect with an editor model scored above either alone (Aider,
  architect/editor mode).
- Granularity has a middle optimum: too few subtasks leave the plan underspecified, too many add coordination and
  failure points (arXiv 2511.01149, 2608.23395). Retrying only the failed subtask cuts retry cost; static
  decomposition with re-execution can raise it (arXiv 2605.15425).
- Passing tests do not establish the requirement: a small model passed a test while changing a rate's meaning
  (Superlinked); configurations reached full build success with task completion under 35% (OpenHarmony Bench).
  Grounding tests in the specification's content matters more than the split itself (arXiv 2607.06636).
- A frontier lead delegating easy subtasks to a local model cut frontier cost by about two thirds without loss
  (Delegent, arXiv 2611.33098); evidence on small models as planners is thin and mixed.

## Consequences

- Atoms stay at their trial size (one behaviour, 1-3 files, tens of lines); no finer split up front. An atom that
  fails goes back to the planner with its evidence, once, to rewrite or split it (retry only what failed).
- The planner and the final verdict stay with the hosted master; the local model codes atoms. Mechanical checks
  (red test, guard, suite, growth) validate each atom; the final check against the request and the live exploration
  remain, because passing tests are not the requirement.
- Local-only planning stays open as a research track: a staged planner (behaviours from the acceptance criteria →
  files located by tools → one red test per behaviour, checked mechanically) measured on the role benchmark before
  the factory relies on it.
- Process skills such as SFLO Waydriver map onto the loop as destination → intent, decisions → the planner's design,
  delivery units → atoms, independent QA → final check and live exploration; the planner gets a short pinned version,
  not the whole skill.

## Implemented

- The atom loop `ops/factory/loop.py` (2026-12-13): plan → atoms → a failed atom, a refused deploy manifest or unmet
  criteria back to the planner (2 revisions, up to 5 while the unmet criteria shrink; replacement atoms only) → final check by the qa slot. Selected by
  `"loop": "atoms"` in the factory config; the step engine stays until the loop has delivered (then it is retired).
- A fixed bar between final checks (2026-12-14, agent decision): a re-check judges only the criteria found unmet, against
  the failure the earlier check reported; met criteria carry over and new problems become follow-ups in the pull
  request. Evidence: control-plane#1 run 1797211659 built 8 of 9 atoms first try, but its three final checks found
  three different edge cases of one "never shows green" criterion (missing host-up data, a healthy sibling series, two
  jobs per target) and the run never converged. Assumption: follow-ups are filed or fixed later; a reviewer hunting
  freely each round is stricter but does not end.

## Not yet decided

- Trimming old tool output from the coder's context within an attempt.
- Test selection for large suites.
