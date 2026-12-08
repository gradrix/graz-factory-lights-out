# Maintenance mode until a stronger local model passes the gates

Status: superseded 2026-12-08 by [product decision 003](../product/003-role-based-multimodel-factory.md) (role-based multi-model factory). Accepted 2026-10-14. Decision maker: the user ("ok, let's put it in maintenance mode", 2026-10-14), on the agent's recommendation after decision 015. Originating unit: `.scratch/autonomy/delivery.md` route check (2026-10-14).

## Evidence

- Small, precisely described changes: 14/16 delivered with the default worker (decision 011 route, phase 1). Retries converge: the 3 hard tasks were delivered 8/9 times over three runs (decision 013).
- Feature-sized work: 2/6 delivered, and 3 of 5 accepted features were wrong, whether run as one task or as a queue (decision 014). Objective-derived checks did not close the gap (decision 015).
- Worker variants are at their ceiling on this model (decision 013). The remaining limit is model capability, which harness work does not move.

## Choice

- Stop building new components: no queue or decomposition work, no objective-check round 2, no phase 5, no self-improvement loop.
- Keep the product as it is for its measured jobs: small precisely described changes and test-writing for moderate modules, with every patch reviewed. Keep fixing bugs found in use.
- Prepare re-measurement for the next model instead. The private benchmark is frozen on the rig (`~/gflo-bench`), and `make rig-gate` reruns all three suites and compares them with `ops/benchmark/gates.json`. The to-do list for that day is [model upgrade](../../model-upgrade.md).
- Gates (thresholds proposed by the agent; the user asked for gate-driven re-testing, 2026-10-14): adopt a new model when small ≥14/16 with ≤1 false accept. Resume feature development when features ≥4/6 with ≤1 false accept. Widen the test factory when large-module tests ≥2/3.

## Remaining assumptions

- The benchmark objectives were written from the reference commits; delivery on objectives the user writes before knowing the solution is unmeasured.
- One run per task is noisy (in decision 013 the 3 hard tasks were delivered 8 of 9 times, not every time); borderline results are repeated before a decision.
- The gate runs whatever code revision is current; a new model is compared with the reference measured at c5e4576.

## Result

(Gate runs are added here and in the history table of [model upgrade](../../model-upgrade.md).)

- 2026-10-15, reference run `flash-baseline` (current model, code c5e4576, through `make rig-gate`): small 14/16 with 1 false accept, features 2/6 with 3 false accepts, tests 1/3. Identical to the earlier mixed-revision baseline, which it replaces in `ops/benchmark/gates.json`. Verdicts: adopt pass, features fail, tests borderline. No repeat (agent): it is the same model, and the tests suite gave 1/3 in all four runs; one module stopped on context overflow (99K tokens over 96K). Maintenance mode stands. The rig slept for 10 hours during one small task's final review; that task (3612b5f, a known hard one) failed the hidden tests regardless, so the count stands.
