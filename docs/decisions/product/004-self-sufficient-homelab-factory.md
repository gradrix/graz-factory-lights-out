# Self-sufficient factory for the home lab and itself, behind tested guards

Status: accepted direction, 2026-12-08. Decision maker: the user (answers of 2026-12-08, quoted below); the ladder, limits and network zones are agent proposals the user can revise. Extends [decision 003](003-role-based-multimodel-factory.md). Effort map: [multi-model factory](../../../.scratch/multimodel/map.md).

## The user's answers (2026-12-08)

1. "Factory should improve the home lab services, and even itself, be self sufficient. I'd say allow as much access and rights as possible but with some well locally tested guards or backups."
2. Web access: "Yes, web access, search and tools where possible or needed."
3. Uncensored models: "Yes, maybe some pen testing or something which is not possible normally, usefull."

## Choice

**Targets.** The home-lab fleet (`~/repos/home-lab`: Ansible-managed hosts node-1, node-2, acer, leds, azure-vm, the rig; services such as Immich, Home Assistant, Postgres, observability, MQTT, offsite backup) and the factory's own repository (gflo). The factory finds work itself (home-lab `docs/todo.md`, alerts and failing checks from the lab's Prometheus/Loki, its own benchmark gaps) as well as taking requests.

**Access grows by rungs; a rung opens only after its guard is proven locally by fault injection** (a deliberately bad change must be caught and undone by the guard before the rung is used for real):

| Rung | The factory may | Guard that must be proven first |
|---|---|---|
| L0 read | read repositories, lab metrics and logs (read-only), search and read the web | none beyond network zones (below) |
| L1 propose | produce patches in its own clones; run tests, lint and `ansible-playbook --check --diff` against real hosts | check mode makes no change (verified on a host by comparing state before and after) |
| L2 branch | commit and push branches to the user's repositories; never `main` | branch protection or a push hook that refuses `main` |
| L3 canary | apply a change to one non-critical target, with a fresh backup and an automatic rollback when health checks fail | injected bad change on the canary is rolled back automatically; backup restore tested |
| L4 production | apply to production hosts, one host at a time, health-checked, with notification to the user (ntfy) and a kill switch | L3 guards plus a restore drill from the offsite backup; rate limit and kill switch tested |
| self | change GFLO itself and redeploy it on the rig | `make check`, the role benchmark not worse than the running version, previous version kept for rollback |

**Hard limits at every rung (agent proposal):** no deletion of data volumes, backups or snapshots without a verified newer backup; secrets stay inside the lab; actions only against systems the user owns (the home-lab inventory and the factory's own sandboxes); the router (`local_only`) stays out of scope until a console fallback exists; every applied change is logged with its diff and how to undo it.

**Network zones (agent proposal).** Web research runs in containers with internet egress through a logging proxy and no route to the LAN, so a malicious page cannot steer a model into the lab. Lab operations run in containers with LAN access and no general internet. A model moves information between the zones only as text handed over by the controller.

**Apps, services and demos** (user, 2026-12-08, [ticket 04](../../../.scratch/multimodel/issues/04-apps-and-test-infra.md)). The factory also builds new, useful apps, services and demos, private or public on `<name>.apps.lmgx.site`, deployed through the home-lab apps platform planned in `~/repos/infra-plan` (workload contract with health checks, expiry and cleanup). It gets its own staging environment on the rig, which also serves as the L3 canary. Public exposure follows the security role's test and the platform's security acceptance.

**Static apps rung (user, 2026-12-08).** "let it create and e2e test and deploy some test app which would be available from the public, e.g. some silly app for my gf ... So make infra as simple for the factory as possible so it (factory itself) could streamline from dev to testing on production if it works." The factory may deploy static web apps (HTML, CSS, JS, images; no server code, no data) to `<name>.apps.lmgx.site` without the full L3/L4 ladder, because such an app has no backend and no route into the lab. Guards (agent design, unit 17): a deploy key that can only write static files under `/srv/apps` on azure-vm; end-to-end browser tests on a local staging copy served by the same Caddy image and headers; the same tests against the public URL after the switch; automatic rollback to the previous release when they fail. Apps with server code stay behind the security role and the platform's security acceptance.

**Public and private apps, and infrastructure the factory grows (user, 2026-12-08).** "Maybe we should a bit separate public and headscale (lan) local apps? ... factory would be creating services which factory other apps and services will be created by factory, so it would grow its own app, functional infra if needed? Or is it too ambitious?" Direction (agent proposal, not yet approved in detail): two zones. Public: static apps on `<name>.apps.lmgx.site` (azure-vm, unit 17), later services after the security role. Private: apps and services reachable only on the mesh, on the existing `<name>.ts.vpn.lmgx.site` pattern of node-1's Caddy, running on a host the factory owns, so it can deploy without touching the lab's own services. The factory may build services that other factory apps use (a database, auth, a job runner) the same way, one proven step at a time; each new kind of service enters through the same ship path with tests and rollback (unit 18).

**Security testing.** A security role, benchmarked first on an isolated, intentionally vulnerable lab (containers on their own network, scored by flags found); then used on the user's own hosts, non-destructive scans first. The public azure-vm is tested within Azure's rules for customer penetration testing. Uncensored models are candidates for this role.

## Consequences

- The working rule "never push, merge or deploy generated changes into the user's other repositories" (CLAUDE.md) now holds until the matching rung's guard is proven; then the factory acts through that guarded path only.
- New roles and suites: security (unit), researcher gains web tools. New units for network zones and web tools, the guard ladder with backups, the factory pipeline with triggers, and the self-improvement loop ([delivery map](../../../.scratch/multimodel/delivery.md)).

## Remaining assumptions

- How much of the lab can be health-checked well enough for automatic rollback is unknown until the L3 unit inventories checks per service.
- Whether local models are reliable enough for L3/L4 work is exactly what the benchmark and the canary record must show; the ladder lets that evidence, not this record, open the rungs.

## Update 2026-12-09 (user answers)

- **Security role targets:** "Lab + real hosts now": deliberately vulnerable lab targets on an isolated network, and non-destructive scans of the user's home-lab hosts (port scans, version checks, configuration audits) from the start. Destructive tests stay limited to lab targets.
- **Check runs (L1) target Linux hosts only, not the rig:** under WSL any account can start Windows programs that run as the Windows user, outside the Linux limits (found 2026-12-09). The check account moved to node-2 and was removed from the rig; rig changes go through the user or the agent.
- **Paid judges:** not used; industry suites are those scored by executing tests (ReviewBench and SWE-Atlas QnA stay out).
