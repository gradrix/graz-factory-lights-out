---
name: so-waydriver
description: Reusable control plane for discovering, mapping, coordinating, and resuming a foggy or context-spanning effort. Use when the route itself needs durable decisions, dependencies, frontier state, or Wayfinder-compatible continuation; callers supply domain-specific delivery and verification policy.
---

# SO Waydriver

## Before the first edit or handoff

Respect read-only and file limits. For advice, skip delivery tracking. For implementation or repair, inspect the target and any existing ticket first.

Check the target root, even without Git. Example projects stay read-only. Read both references together **before any write**. From the skill location resolve `R` to the directory containing [tracker.md](references/tracker.md) and [execution-runs.md](references/execution-runs.md). Use two file reads, or `cat "$R/tracker.md" "$R/execution-runs.md"` in a POSIX shell. Require both headings, “Tracker Operations” and “Execution runs”.

**One ticket.** If the action is clear, authorized and verifiable as one unit, with no linked run or coordination needs, claim or resume one ticket. Check its owner and blockers, record acceptance and reread it before editing. Preserve unrelated target fields. Keep the candidate, checks and independent reviewer’s exact probe and result there. Reread after closure. Skip the paired steps below. Promote the same ticket if coordination becomes necessary.

**Linked run.** For coordinated work or any existing linked run, continue here. Keep the original pair on resume.

1. **Paused pair found? No writes yet.** Check ownership, blockers and evidence. On Windows run [verify_pair.ps1](scripts/verify_pair.ps1) now: `& '<script path>' -Unit '<unit file path>' -State paused`. Require `Paused pair verified`. Elsewhere recompute and compare the saved contract digest. Reading a snapshot alone is insufficient. Only then change both statuses to `active` with the current owner. Preserve paths and evidence.
2. Only for a new unit, follow the tracker’s claim procedure. Check what must stay unchanged against the target, transferring only requested fields from any example.
3. **Stop before editing the deliverable.** After the last record write, verify from the target root in a separate tool call. Windows PowerShell: run the same verifier as `& '<script path>' -Unit '<unit file path>'` without Python. Elsewhere run [verify_pair.py](scripts/verify_pair.py) with the unit, run and snapshot file paths. Require `Active pair verified` and the matching SHA-256. A skip or error blocks editing. If no compatible helper is available, read both saved files together and independently recompute the snapshot hash. Check active statuses, ownership, reciprocal paths and digest before proceeding.

**After editing**, hash every changed deliverable and test. On Windows run step 3 again with `-Files @('file1','file2')` using the actual changed paths. Save its exact `Candidate:` line in the run alongside observed checks. Set both records to `waiting` with `Next: independent review`. Only a fresh reviewer passing that hash permits `accepted`. Link their verdict under `Evidence:` in the unit.

**Last action after every status change**, including acceptance after a reviewer returns: reread both saved records together. On Windows use the same `-Files` list plus `-State waiting` or `-State accepted` after the final write. Repair mismatches before reporting. A prior check expires on either record write.


A destination has arrived but the route is not fully visible. Chart only what can be seen, resolve the decisions that clear the fog, then drive acceptance-bearing work until the destination is reached or no safe route remains.

## Preserve the decision map

The decision map is a canonical index, not a store. A decision lives in exactly one ticket or lasting decision record; the map gists and links it. Refer to maps and units by their human-readable names, with ids carried inside links.

Keep the upstream-compatible decision surface:

```markdown
## Destination

<the accepted end state>

## Notes

<domain, standing preferences, compatibility base, and capabilities to consult>

## Decisions so far

- [<resolved decision name>](link): <one-line consequence>

## Not yet specified

<in-scope fog not yet sharp enough to ask as a precise question>

## Out of scope

<conscious boundaries held outside the frontier>
```

Use the configured issue tracker. If none exists, use `.scratch/<effort>/map.md` with decision tickets under `.scratch/<effort>/issues/`. Read [tracker operations](references/tracker.md) when creating or adapting the carrier.

Apply [decision trail capture](references/decision-trail.md) while working and on continuation. Preserve reached questions and answers, considered options and journey events across evolving destinations; keep current tracker authority and historical capture distinct. Persist capture before dependent commitments, handoffs and replies, including decisions resolved without delivery work.

## Clear fog proportionally

When work introduces or changes domain concepts, language, relationships or rules, read and apply [domain modeling](../so-domain-modeling/SKILL.md).

A decision ticket is a precise question whose answer changes the safe route. It is not an implementation slice. Preserve Wayfinder's four types:

- **Grilling:** preference, intent, or domain choices. Apply [autonomous discovery](references/discovery.md); involve the person only when the consequential answer remains theirs.
- **Research:** facts outside the working context. Use `smart-shot-open` when available, or the same primary-source, multi-domain evidence outcome with available tools.
- **Prototype:** a concrete experiment can answer what discussion cannot. Apply [prototype guidance](references/prototype.md).
- **Task:** action or access needed before a decision can be made. Complete it when authorized; otherwise persist and communicate the blocker while independent work continues.

Fog becomes a ticket when its question can be stated precisely. Resolving a ticket graduates newly visible questions and removes that patch from **Not yet specified**. Out-of-scope work is closed as a boundary, not carried as fog.

On continuation, reconcile material user prompts, feedback and discovery results with recorded commitments. Preserve stated requirements and reasons with source pointers; attribute each choice to its human or agent author. Keep agent defaults and inferred rationale distinct from human approval. Apply explicit corrections in place, update affected acceptance, and reopen unresolved conflicts. Update current requirements in place when an accepted correction replaces them. Preserve decision reasons rather than transcripts of deliberation. Persist material changes in the map, affected units and lasting decisions before responding, including decision-only responses. These records must agree with the latest material input.

Classify lasting records as **product** (behavior, feature, content, UX, business rule) or **architecture** (technical structure, platform, data, integration, security boundary, scalability, operations). Follow the project's decision-record location; otherwise place them under `docs/decisions/product/` or `docs/decisions/architecture/`. Both human and autonomous lasting decisions use these records. Include the choice, decision maker, rationale, supporting evidence, remaining assumptions and the originating unit or ticket slug. Link changed documentation and decision records back from that unit. When a decision changes, update its existing record at its stable path with the current choice, reason, decision maker and evidence. Align affected documentation, specifications, glossary and acceptance with that choice; distinguish accepted direction from implementation still pending. Before replacing a decision, verify that its prior accepted state is recoverable in version history; record any history gap before proceeding. Keep review evidence bound to the contract and candidate it actually assessed. An unresolved conflict stays open with its affected work identified. Reconcile accepted discovery results into existing project documentation; the ticket and map link the authoritative record.

## Drive delivery separately

When enough decisions are clear to build, create or resume a linked delivery map; keep implementation units separate from Wayfinder decision tickets. Locally use `.scratch/<effort>/delivery.md`. In an issue tracker, use a linked delivery-map issue with its own acceptance-bearing child units.

Delivery units are coherent vertical changes with observable acceptance, real dependencies, candidate identity, and current evidence. The frontier is the open, unblocked, unclaimed set. Keep one maintained-product mutation unit active unless isolation and merge/revalidation are demonstrated. Non-mutating research and checks may overlap when their inputs are frozen and their outputs retrievable.

A caller may supply implementation and verification capabilities. Waydriver records their units, candidate identities, evidence, and blockers without imposing a domain-specific delivery or verification policy. A repair creates a new candidate and reopens affected evidence.

When starting or resuming a delivery unit, read [execution runs](references/execution-runs.md) and bind its execution record to the unit and accepted contract. Keep pending inputs, repairs and acceptance resumable through that binding.

## Continue safely

Each context begins from the destination, frontier, active candidate, decisions, fog, blockers, and evidence, not replayed conversation. Claim before mutating and persist resolution before taking another unit.

One mutation-bearing unit at a time is the focus invariant, not a forced session ending. A session may continue into the next safe frontier unit while context remains reliable. At a context boundary, leave enough state for a fresh executor to continue without guessing.

Drive until the destination has current acceptance evidence, every remaining route is blocked, or a consequential preference or authority decision cannot be derived safely. Ask a person only for that irreducible input; resume independent frontier work before and after the request when possible.
