# Trail storage operations

Keep [decision trail meanings](decision-trail.md) independent of their carrier.
Prefer the effort's explicitly configured trail storage and native identifiers,
links, history and human reading interface. A tracker binding alone does not prove
that its backend is also configured to hold the trail.

## Establish one authority

Resolve the binding from explicit project configuration or an already established
trail. Record its evidence, effort identity, location, account/tenant and visibility
where applicable, native read/write route, and human reading route. Reuse equivalent
existing configuration; no particular configuration filename, database, SDK or
harness is required.

Verify that the bound carrier preserves event identity, source references,
corrections, destination revisions and retrievable historical content. Check how a
person reads questions, answers, prior destinations, uncertainty and original
sources. Native UI, ordinary text files or a verified readable view can satisfy
this; an opaque database file without a working reading route cannot.

When there is no binding or existing trail, use readable Markdown under `trail/`
in the effort's established private record home. Link this home from the effort or
task. Do not create a map solely for capture. Default entries and source excerpts
must be readable with ordinary file tools, without starting a database or service.
Existing safe text carriers that preserve the contract need not be migrated.

```text
trail/
├── README.md              # authority, scope, reading route and coverage
├── events/                # complete immutable Markdown occurrences
└── sources/               # only necessary retained original text and provenance
```

An occurrence includes its session and source order; filenames do not determine
causality. A session-owned append journal is also valid when its writer detects
incomplete entries and can recover committed history. Readable JSON/JSONL remains
an option; SQLite, Beads or another configured backend remains an option. Select
by demonstrated capability and the established binding, not by a universal ranking.

An unavailable, ambiguous or inadequate configured carrier is not an absent
configuration. Keep the binding, report capture as pending/incomplete and preserve
unacknowledged entries in a clearly labelled local pending area if necessary. That
area is a retry queue, not a second authoritative trail. Reconcile stable IDs and
source references into the configured carrier when available; verify read-back
before closing the pending state. Do not proceed with a dependent commitment while
its required capture is incomplete.

## Publish and verify

Use native transactions, safe append operations or complete temporary-file
publication appropriate to the carrier. A partial write must not hide prior
committed history or be mistaken for a complete occurrence. Parallel writers need
separate ownership or the carrier's concurrency control. Do not silently steal an
active writer's claim. Surface incomplete tails, abandoned staging entries and
unresolved conflicts before claiming complete capture.

Recognize a retry by immutable source/event identity. Exact retries do not add
another occurrence; conflicting content under the same identity is an error. A
later repetition of the same question has a new occurrence identity. If the
carrier namespaces IDs, qualify cross-source links rather than retargeting them.
Corrections add linked occurrences and retain the earlier evidence.

Write existing source text by mechanical retention or reference, never by model
regeneration. For chat replies, stage structured facts and a pending source reference before
emission; do not generate a second prose body in storage. Mechanically bind the
emitted reply afterward. Requested deliverables may have another canonical home. Verify the committed entry's identity, source binding and reading route.
An emitted reply whose immutable source is not available yet remains explicitly
pending until reconciled; do not manufacture a replacement answer to close it.

A generated readable view is derived, not another editable authority. Identify the
canonical revision/event set it represents. Refresh and verify it at the capture
boundary; label it stale if its backing records change or refresh fails. Retain
historical source links and destination formulations, not only the current summary.
Provider acknowledgements, source availability and human-view freshness are distinct
checks; a successful write alone does not satisfy all three.

## Continue, move and retain

On continuation, resolve the same binding and inspect the affected history, pending
entries and current destination revisions. Treat a rename, new chat or execution
run as continuity unless evidence establishes a different effort.

A storage move requires an explicit new binding, preserved identities and history,
verified export/import and human access, then an explicit authority cutover. Mark
the old location read-only/redirected. Do not operate two editable authorities or
silently move to a different account or visibility.

Apply the project's retention policy to source bodies, indexes, readable views,
exports and backups. A redaction marker does not erase a retained body. Keep the
historical occurrence and a tombstone where permitted; report the actual scope of
erasure and any inaccessible copies.

Optional helpers may implement these operations. Their existence does not require
hooks, a background service, a vendor-specific API, or an automatic tracker install.
