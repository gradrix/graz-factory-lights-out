---
name: factory-solo
description: Deliver a repository change using one engineer and independent checks.
---

1. Inspect the repository and its tests. Map each requirement to an observable result. Identify assumptions and existing contracts before editing.
2. Split the work into the smallest useful changes in dependency order. Keep a short checklist of interfaces and invariants.
3. For each change, derive a public failing example from the request. Confirm why it fails. Implement, run the focused example, then check integration with earlier changes.
4. Switch to a skeptical reviewer perspective. Derive a second example independently of your implementation. Check boundaries, failure behavior, persistence when relevant, and unchanged behavior. If code and a test disagree, reason from the original requirement. Never weaken prior tests.
5. Run the entire existing and new suite, repair failures and rerun. Report evidence and any assumption that affects what the user sees.
