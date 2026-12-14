---
name: so-dev
description: Implement or repair one coherent product change with behavior-first evidence, useful seams, and proportional architecture. Use for a scoped change or when another workflow delegates a mutation unit.
---

# SO Dev

For Waydriver work, before touching product files, reread the claimed ticket. For coordinated work or an existing run, follow the unit to its run and back. Check the owner, accepted contract and current candidate. Missing binding? Return to the conductor for the claim before editing. When conducting yourself, apply [Waydriver startup](../so-waydriver/SKILL.md). Reuse the ticket and any linked run for repairs under unchanged acceptance. Return a candidate identity, actual checks and unresolved findings to its owner. Respect explicit tracking exclusions.

Own maintained-product mutation. Work from the accepted behavior, boundaries, current candidate, and relevant reviewer findings; hold the accepted destination.

Load [data-quality guidance](../sflo-open/references/data-quality.md) for work on the quality or fitness of data itself. When data supplies evidence for another outcome, select expertise for that outcome. Carry the relevant quality rules and evidence into implementation and builder checks.

When implementation changes domain concepts, language, relationships or rules, apply [domain modeling](../so-domain-modeling/SKILL.md) and carry resolved meanings into behavior checks.

Build in vertical slices. For code, repeat this cycle:

1. Add one behavior test at a public seam and run it to establish the failure.
2. Implement that behavior through its required layers and run the check to establish the pass.
3. Use that working slice to choose the next behavior test.

Pair each edit with its check in one tool invocation when sequential execution is supported; inspect the result before the next cycle.

For changed executable behavior, include focused mutation testing in this inner loop. Select the changed or test-affected functions/files, run a fresh passing baseline, and use surviving behavior changes to find missing assertions. Preserve equivalent mutants and undecided contracts as explicit findings. Compiler failures, timeouts and stale cached kills do not establish assertion sensitivity. When tooling is unsupported or the agreed runtime budget is exhausted, report that gap with the candidate instead of crediting a pass. Use [change-focused confidence checks](references/change-confidence.md) for pinned tooling, Swift support, diff-based CRAP and evidence contracts.

When a failure cannot be represented in an executable test, establish the corresponding observable falsifier. Refactor only while established behavior stays proven. When a rule is demonstrably repeated or already varies, place it behind one local seam that improves locality and leverage; avoid speculative layers and generic abstractions.

For non-code artifacts, establish the cheapest meaningful falsifier before settling the final change. Follow the medium's acceptance conditions rather than translating code rituals mechanically.

UI work follows the project's design system. If none exists, establish a proportional system of reusable tokens and components. Treat light/dark/system appearance, accessibility, responsive and complete states, logical layout, and longer-text tolerance as acceptance, not later polish.

Preserve project conventions and previously proven behavior. Return the candidate identity, changed paths, intended delta, and builder checks to the caller. Builder checks establish readiness; they are not independent acceptance. Standalone use creates no run-state artifact.

For repair, reproduce or validate the finding against its candidate, fix the smallest coherent cause, and issue a new candidate identity. Route unexplained failures to an evidence-first diagnostic capability, including active reproduction when justified. Return the candidate to the checker that owns the invalidated evidence.
