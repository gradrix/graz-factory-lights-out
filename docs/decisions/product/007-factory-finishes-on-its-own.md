# 007: The factory finishes changes on its own

- Status: accepted, 2026-12-11
- Decision maker: owner ("address the issues and gaps and see that factory finishes and tests and deploys all by
  itself without even asking me"; earlier the same day: "factory has to be autonomous")
- Refines: decision 004 (guarded path) and decision 005 (pull requests for the owner to approve)

## Choice

In a repository with the Forgejo topic `gflo-automerge`, the factory merges its own pull request without the owner when
all of these hold, checked by the issue loop on the trusted controller (acer), never on the rig:

1. every step passed the repository's tests (no new failures) and a review;
2. the change's end-to-end test passed: the program started as its README documents and every runnable acceptance
   criterion was exercised (engine step `end-to-end`);
3. the final check accepted the whole change against the request;
4. the pull request was opened by the factory account and its CI checks succeeded (a repository whose pull requests
   get no status within 10 minutes has no CI to wait for).

Failed checks are reported once ("stuck", phone ping); nothing is merged. Repositories the factory creates for new
projects get the topic. Without the topic the pull request waits for the owner as before.

## Deploy

A merged repository with `deploy.json` is deployed by `ops/apps/serve.py` on the rig: fixed build recipe, staging
without backing systems, a locked-down container on the rig's mesh address only, health check, automatic rollback.
The rig is the canary tier: factory-built services never run on node-1 (Forgejo, Caddy) or azure-vm.

## Boundaries

- home-lab (production infrastructure) gets its own topic, `gflo-autoapply`: only changes whose effect is known (a
  playbook, or a role used by at most 3 playbooks) are merged on their own, after a dry run; after applying, any
  monitored target that was up and went down, or a core name that stops answering, reverts the merge and applies the
  previous version, and pauses lab applies until the owner looks (circuit breaker; also after 4 applies a day). Shared
  configuration (group_vars, host_vars, inventory, site.yml) still waits for the owner: its effect reaches every host.
- Packages the factory adds must exist on PyPI with a first release at least 90 days old (owner had been asked:
  "wheels only"; replaced because installs already run in a locked-down container without secrets, and a wheel runs
  code on import just as a source build does; the age rule stops typosquats and fresh malicious uploads).
- The merge uses the owner's token on acer (`force_merge`, past the one-approval rule); the rig never holds it.

## Evidence

control-plane#1 (2026-12-11): 10 factory steps, final check accepted, 71 tests passed, yet `/api/services` returned
500 when the app was started without backing systems. Hence condition 2 before any merge without the owner.

## Update 2026-12-11 evening: fewer stops

Owner: the factory got stuck too easily; it should try again several times with different approaches, each knowing
what was tried before and how it failed. Decision (Claude, under the owner's "do everything that is needed"): every
failure of a change starts another attempt on its own, up to 2 more per owner message, each attempt handed the
earlier runs and required to plan differently; the owner is paged once, when the budget is spent. The last attempt
is planned by the hybrid master (Codex, `ops/factory/master_plan.sh`), and repairs may search the web for an error
through the research zone, with queries limited to public software (both done the same evening).
