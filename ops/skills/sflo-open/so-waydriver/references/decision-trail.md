# Decision trail capture

Preserve how an effort arrived at its present direction: the reached questions and
answers, options actually considered, and events that changed the journey. Capture
works for any domain. Replay and visualization consume this record later; capture
does not require either.

## Coverage and timing

Capture every explicit question reached in the work, including clarifications,
research questions and agent-resolved choices, even when it does not merit a
ticket or lasting decision. A reached question has actually been asked, investigated
or explicitly resolved. Preserve unanswered and partly answered questions as such.
A response can resolve, partially answer, or explicitly leave a question unknown;
record that state independently of the answers link. One response can address
several questions; link each affected question rather than
silently dropping the others. A direction supplied without a question is an event;
do not manufacture a preceding question.

Keep occurrence type, selection disposition, execution state, test outcome and
evidence basis distinct. A tested failure can still have been selected or executed;
an unknown result does not mean no test happened. Preserve who reported an outcome
without upgrading that report to independent verification.

At a reached fork, retain the options actually offered or evaluated and their known
disposition: selected, rejected, deferred, untested or withdrawn. Unknown disposition
stays unknown. An untaken option may be recorded; questions that would only arise
down that option are not. Planned tickets and fog remain in the tracker until
reached; creating a ticket alone does not mean its investigation happened.

Preserve the question's readable wording, option identities and labels, and any
explicit recommendation with its author, source and stated reason. Recommendation
is separate from selection: the chosen answer may differ. Missing recommendations
remain unrecorded, never inferred from the eventual choice. Link each selected
option to its question so replay can show questions as nodes and answers as the
route; journey events remain distinct from those questions. Retain these words
through the same source-once contract below, not a second generated explanation.

Persist new capture before the next dependent commitment, handoff or user-facing
reply, including decision-only replies. This is part of doing the work, not a
closing summary. On continuation, read the affected current records and relevant
trail entries, not the entire history. Capture the new input's effect before acting
on changed direction. A status-only message need not create a journey event.
An explicit status question still needs its answer captured. Include answers
produced in the current turn: an "answered" label or a pointer to a mutable reply
does not preserve the answer; retain its content or an immutable source reference.

## Destinations and journey events

Give each destination a stable identity and each accepted formulation a revision.
Keep the words and source that established the initial destination. Classify later
changes by their demonstrated meaning, not by the number of prompts or chats:

| Event | Meaning to preserve |
|---|---|
| Clarification or correction | Refines intent or corrects an earlier misunderstanding; says which interpretation was wrong |
| Revision or replacement | Changes previously accepted intent from this point; retains the earlier destination revision |
| Addition | Creates another destination without silently cancelling the existing one |
| Split or merge | Creates explicit destination lineage; identifies what continues, is replaced or stays shared |
| Pause, resume, cancellation or completion | Changes pursuit/status, not the meaning of earlier choices |
| Discovery, constraint or evidence change | Records what changed and which questions, choices or destinations it affects |
| Reopen, reversal or conflict | Connects the prior answer to the new evidence or competing direction; unresolved conflict remains unresolved |
| Outcome or failed attempt | Records an observed result that changed the route, distinct from a proposed or implemented choice |

One event may affect several destinations. Relate it to their relevant revisions;
do not duplicate it or force a single-parent tree. An ambiguous follow-up is a
pending interpretation, not accepted replacement. Resolve it through the owning
workflow's discovery/authority rules. Record whose choice it was: a human answer,
an agent decision, a proposal, and inferred intent are different claims. A new chat
is not automatically a new destination, and a new prompt is not automatically a
revision. Resume an existing trail when the effort continues.

## Authority and storage

[Tracker operations](tracker.md) continues to own maps, tickets, claims, dependencies
and current decisions. The trail owns historical occurrences and links to those
records; it is not another backlog or current answer store. A question may live
only in the trail when no tracker unit is justified. If later promoted to a ticket,
link the existing question identity rather than recapturing it as a new question.

Keep source text once. When an answer, question or rationale already exists,
capture its immutable source reference and the new relationships; do not regenerate
its body as another narrative. Retain necessary excerpts by mechanical copying,
with source identity and content hash. New content may be authored once in its
canonical home. For an answer intended for chat, the emitted reply is its canonical body. Before
emission, retain only IDs, typed facts, relationships and a pending source binding;
do not draft a prose answer or rationale in a file and generate it again in chat.
After emission, retain/reference the actual reply mechanically and reconcile the
pending occurrence before dependent work. A requested document may instead be the
canonical deliverable; link it without regenerating its body in the trail.

If the emitted reply is not yet accessible as a durable source,
keep its binding pending and reconcile it at the next capture boundary before
dependent work; incomplete source binding is not complete capture. This needs no
mandatory hooks: imports or explicit capture tools can implement the same portable
contract. Harness-specific source access belongs in an optional adapter.

Apply [trail storage operations](trail-storage.md) to resolve one authoritative
carrier and its human reading route. Use the established configured backend when
present; without one, use readable local Markdown. Backend unavailability leaves
capture pending, not silently relocated. Storage-specific helpers are optional.

Bind records to stable project and effort identities; a readable slug is an alias,
not their identity or order. Keep session identity separate from execution-run
references: an effort can span sessions and runs, and a question can precede any
run. Reference relevant existing runs without manufacturing one for capture.

Order source occurrences within their session by source sequence. Across sessions,
preserve explicit causal predecessors and leave unsupported order unknown. A
reader may choose a deterministic display order for unrelated events, labelled as
such; filenames and timestamps do not establish causality. Noncausal `affects`
links do not impose order. Detect missing references and causal cycles rather than
silently producing a plausible route.

## Record contract

Session header: effort/map or task link, source-session identity when known,
capture-session/writer identity, capture start, source
locator convention, and coverage boundary (prospective from a stated point, or
backfilled from named sources). Preserve source order separately from recording
order. Do not invent timestamps: unknown occurrence time remains unknown; recording
time is not substituted for it. A fresh capture context has a new writer/session
identity even when continuing the same effort. Preserve original source-session
identities separately; an unknown one remains unknown.

Each event has a stable, namespace-qualified identity, kind, destination identities/revisions, actor and
applicable state, occurrence time/order if known, recording time, source locator, concise
content, and any explicit relationships. The following Markdown shape is portable;
equivalent existing structured records may retain their own syntax.

```markdown
## <event-id> — <human-readable title>

Kind: question | answer | destination | journey | correction
Destinations: <destination-id>@<revision>, ...
Actor: <human/agent/unknown identity and authority>
State: <selection/execution/test fields as applicable>; Evidence: <reported/verified/unknown>
Occurred: <source timestamp or unknown>; Source order: <message/observation ordinal>
Recorded: <capture timestamp>
Source: <retrievable message, comment, file revision or observation locator>
Basis: recorded | reconstructed | unknown
Links: <relation>: <event-id or version-bound record>, ...

<Question, answer, destination formulation or event; concise rationale/evidence
and remaining assumptions where a choice is made. Options and dispositions only
when actually considered.>
```

Relations include `answers`, `caused-by`, `revises`, `corrects`, `adds-to`, `split-from`,
`merged-from`, `reopens`, `supersedes`, `affects` and `records`. Use only supported
relations. An answer links the question it answers; a destination revision links
its predecessor; a recorded outcome links the relevant choice or attempt when known.
Keep IDs unique across session files and qualify cross-effort references.

Each destination revision retains its formulation or immutable source, predecessor
and the source occurrence that introduced it. Events reference the revision in
effect then, not a later interpretation. A changed method or discovered constraint
does not by itself create a new destination. Reconstruction is an explicitly
labelled overlay on retained sources; verify its meanings and links before accepting
it as history. Referencing every message is not proof of question/answer coverage.

Reference authoritative ticket/decision content at an immutable revision or stable
comment ID where available. A mutable path alone cannot establish what was known
then: retain the necessary minimal as-of excerpt with provenance when no immutable
reference exists. This historical excerpt is not a second editable decision. Link
artifacts, affected subjects and evidence with meaningful names so a later reader
can start from something puzzling in the present and follow its supported causes.

## Evidence boundaries and acceptance

Backfill only from accessible evidence, marking reconstruction, unknown authorship,
missing options and gaps in coverage. Preserve an event's original occurrence order
when known even if captured later. Historical inference is not human approval or
contemporaneous certainty. Never infer that no question occurred merely because no
ADR exists. Summaries of explicit rationale are sufficient; private deliberation,
secrets and whole transcript dumps are not capture targets.

Before claiming capture complete for an interval, reconcile its source messages,
reached Q/A and material journey events against the entries. Check duplicate IDs,
resolvable links, correct answer/destination attribution, and that considered
alternatives have not grown invented descendants. Declare the covered interval and
any omissions or inaccessible sources. Structural validity alone does not establish
historical accuracy or complete coverage. A write failure leaves capture incomplete;
preserve the pending entries and report it before dependent work proceeds.
