# Resource control

## Automate repeatable work

Before repeated or data-heavy work, consider automating predictable parts that would consume substantial model turns or context. Weigh setup effort against avoided reading, repetition and expected reuse. Follow established project tooling; use scripts for execution, assertions, waiting and aggregation, returning compact outcomes and relevant failures. Use model judgment for unresolved decisions and visual quality. Retain useful exploratory journeys as repeatable checks.

For logs and inventories, return the requested fields, aggregate counts and relevant failure excerpts; retain full artifacts on disk. Select source files and sections from the current question. When output is truncated, retrieve the missing relevant portion with a narrower query.

At a new work-unit boundary, dispatch a fresh context with the accepted outcome, candidate, relevant constraints and evidence paths. Keep related repairs together while that context remains useful. Batch small changes sharing one acceptance boundary. Compare model turns, context size, elapsed time and verified coverage when choosing execution methods.

## Idle work has an event owner

Use the harness's completion or attention event when available. Keep one conductor responsible for collecting results. Ordinary status collection, elapsed-time checks and backoff run in tools without a model decision on each iteration. A worker returns its result or blocker once; unchanged progress is not another assignment.

For native thread waits, batch active targets and retain each returned cursor. Wake for completion, failure, required input or a deadline that changes the next action. Consume an already-delivered final once. Prefer the longest bounded wait the harness permits; keep output compact and respect its interruption and user-update requirements. Avoid wrapping a long wait in repeated short tool waits. For Codex code-mode, an initial yield at least as long as a 55-second native wait avoids extra model turns just to retrieve the pending tool result:

```javascript
// @exec: {"yield_time_ms": 60000, "max_output_tokens": 1200}
const result = await tools.mcp__codex_app__wait_threads({
  targets, // active thread IDs, host IDs and latest afterCursor values
  timeoutMs: 55000
});
// Persist returned cursors; expose only actionable changes or the checkpoint.
```

When a future schedule or human input is the only dependency, persist the waiting state, event/deadline, resumption owner and delivery mechanism. Release the active claim while parked. An observation process may wait without inference; a callback must be a capability actually available and authorized. If automatic resumption is unavailable, state the required manual continuation rather than promising a callback or opening a model-based polling loop. Continue genuinely independent work without reopening completed workers.

## Count the effort, not just one invocation

At a spend-sensitive start, record the available resource policy, measurement source, initial usage and next checkpoint in the existing run. Include conductor, builders, reviewers, experiments, nested model calls and retries. Keep processed, cached, fresh and output tokens separate; quota percentages and monetary charges are different measurements. Reconcile actual session/attempt IDs with dispatch receipts: a matching count does not prove inventory. Missing usage is unknown, not zero.

Use a deterministic receipt reader when available. For Codex, prefer unique per-response receipts over cumulative histories that can be revised on resumption. Merge split logs by request identity; never add a cumulative snapshot to the receipts it summarizes. Time-window accounting needs timestamped receipts. Retain ephemeral worker receipts before releasing their workspace.

The optional `run-meter` skill provides a read-only reader. From its installed directory, an explicit processed-token policy can be checked with:

```sh
bun Tools/Measure.ts --input root.jsonl --input worker.jsonl \
  --expected-sessions 2 --since 2026-01-01T00:00:00Z \
  --max-processed-tokens 1000000
```

The number is an example, not a default policy or quota conversion. Its cap check exits 0 within the declared observed inventory, 2 when exceeded, and 3 when coverage is unknown. It is a pre-dispatch checkpoint, not a runtime kill switch. Preserve existing runtime deadlines, cancellation and authorization controls.

Before another repair dispatch or live-model experiment, refresh spend and name the unresolved finding or new evidence the next attempt can produce. Run known deterministic falsifiers first. If the previous failure recurs without new evidence or progress, diagnose the unchanged cause or revise the boundary before repeating the attempt. At an explicit limit, persist the candidate and next action; further inference requires its owner's decision. Without an explicit cap, make a justified scoped continuation rather than inventing a quota allowance or stopping useful work at an arbitrary number.

Unattended work needs an enforced attempt allowance, whole-attempt deadline, cancellation, deduplication and failure escalation. Resolve these design-changing boundaries and evidence for success before broad implementation. A per-worker deadline does not bound the development effort or several workers combined.

## Review a stable candidate

Handoff acceptance, candidate and relevant dependency identities, unresolved finding IDs with falsifiers, evidence for repairs, invalidated coverage, and the next owner/action. Link retained evidence instead of replaying the builder's conversation. Carry this handoff into the next work unit's fresh context; keep related edits and repairs within the current unit.

Use existing immutable snapshots when available. The bundled helper freezes an explicit file/dependency inventory into an exclusively reserved review directory:

```sh
bun scripts/handoff.ts freeze --root /project --out /private-run/candidate \
  --file src/job.ts --file tests/job.test.ts
bun scripts/handoff.ts verify --snapshot /private-run/candidate \
  --candidate RETURNED_SHA256
bun scripts/handoff.ts verify --snapshot /private-run/candidate \
  --candidate RETURNED_SHA256 --current-root /project
```

Script paths are relative to the installed `sflo-open` directory. Include relevant dependencies; the helper cannot discover semantic completeness. It copies source bytes without changing them, records hashes and modes, and rejects symlinks, traversal, reused output directories, extra snapshot files and drift. Review the snapshot; before acceptance, verify it and current source against the pinned identity. Source drift leaves current-tree acceptance open. These local checks are not a hostile-concurrency security sandbox.

Keep one findings ledger per unit. A new review brief includes the changed candidate, retained failure probes and builder results, plus the reason for each reopened coverage area. Preserve independent risk discovery; the brief does not constrain the checker to known findings. Reuse unchanged passing evidence. Source mutation during review creates a new candidate, not an instruction to reconstruct old bytes.

Repeated failures, abnormal spend or a rejected completion can justify the existing `so-retrospective` capability when available. Keep it a targeted diagnosis of the observed pattern, not an additional stage on every task. Its improvement proposals still need implementation and behavior evidence.
