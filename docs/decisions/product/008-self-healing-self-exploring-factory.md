# 008: The factory heals its own pipeline and explores its apps

- Status: accepted, 2026-12-12
- Decision maker: owner. Asked "would the factory be able by itself to add and test features to the control app or
  another new app or modify an existing app? Or was it a hardcoded flow pushed and babysat by you? Make it autonomous,
  self healing and self exploring, with awesome observability", then chose these options when Claude asked.
- Refines: decision 007 (the factory finishes changes on its own) and decision 004 (guarded path)

## Why

control-plane#1 (2026-12-11..12) took 14 builds and about 11 interventions by Claude or Codex. Each one fixed the
factory's pipeline (empty repository, reviewer settings, dependencies, final check, end-to-end step, shared state,
CI runner, deploy.json shape, mesh door) and then posted "retry". The local models wrote all of the app code; nobody
edited it by hand. The app went live serving empty pages, because it was built against settings production never
sets, and no check used the live app.

## Choice

1. **Self-healing, with checks.** When a build fails because of the factory itself rather than the requested
   change, a hosted model (Codex or Claude) writes the fix to GFLO's controller code. The fix merges and deploys on
   its own once all of these pass:
   - the full test suite;
   - a fresh, independent hosted review of the fix;
   - a failing-then-passing test for the failure.

   The original request then retries automatically. A fix that makes things worse is reverted. After 2 bad fixes in
   a row, self-healing stops and the owner is paged. Every fix sends one phone notification. Secrets never go to a
   hosted model, and the public-repository rules still apply.
2. **Self-exploring.**
   - (a) After every deploy, the factory uses the live app in a browser with production data, checks it against the
     request, and reopens or files an issue for each gap.
   - (b) It looks at its apps and the lab and opens suggestion issues.
   - (c) It builds the suggestions it rates as small and low-risk without waiting. Everything else waits for the
     owner's approval (a thumbs-up or a reply).
3. **Observability.** Every run's stages, outcome, cost and interventions are visible in Grafana. The figure the
   effort is judged by is the share of requests delivered **without a manual rescue**. Every rescue is recorded.

## Boundaries kept

Routine changes in the lab still go through the guard ladder (decision 004). Changes to the owner's services on
node-1 and azure-vm still need the matching rung. Public exposure still needs the security role. A self-healing fix
may not weaken a check, a guard, a budget or these boundaries: the review refuses such a fix, and the owner decides.
Self-built suggestions may not change the lab or anything public.
