# 009: Atoms for the local coder, and a budget on code growth

- Status: accepted, 2026-12-13; atom mode on trial (first measurement on control-plane#1's open gaps)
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

## Not yet decided

- How the engine plans repairs in atom mode (a failed atom back to the planner with its evidence, to split or to
  rewrite).
- Trimming old tool output from the coder's context within an attempt.
- Test selection for large suites.
