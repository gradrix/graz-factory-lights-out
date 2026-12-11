# Forgejo as the factory's control surface; Ansible deployments through it

Status: accepted direction, 2026-12-09. Decision maker: the user ("The question is if factory should be allowed to do ansible deployments, and change improve the existing service and infra? if it should - and if Forgejo supports it - do it that way"), choosing among options the agent laid out in [ticket 05](../../../.scratch/multimodel/issues/05-control-surface.md). Builds on [decision 004](004-self-sufficient-homelab-factory.md).

## Choice

**Yes, the factory may deploy with Ansible and change existing services and infrastructure**, as decision 004 already set: by rungs, each opened only after its guard is proven. Forgejo carries that path:

| Step | In Forgejo | Rung |
|---|---|---|
| A task, a question, an idea | an issue; its comments are the thread (questions, plan, progress, acceptance evidence, reply) | — |
| Board | project board (Kanban) | — |
| Proposed change | branch + pull request by the `factory` account; it cannot push to `main` (protected branch) | L2 |
| Checks on the proposal | Forgejo Actions on the pull request: lint, tests, `ansible-playbook --check --diff` as `gflo-check`, results posted on the PR; runs on an untrusted runner without the vault | L1 |
| Approval | merge to `main` needs the user's approval (required approval, applies to admins; workflow and protected files need the user) | gate |
| Deploy | on merge, a trusted runner (vault, deploy key) applies to a canary first, health-checks, rolls back on failure, then production host by host, reporting back in the issue and to ntfy | L3, L4 |

Later, by evidence: auto-merge for change classes that passed L3 without incident (agent proposal, needs the user).

**Self-work.** A goal tree (destination → objectives → measurable signals) in the forge; the factory turns signals (alerts, failing checks, `docs/todo.md`, benchmark weak spots, upstream releases, research) into its own issues labelled `factory-proposed`, worked behind the user's tasks.

**Status page.** Extend Homepage and Grafana (rig metrics, a "Factory" dashboard, `managed_by` per service) instead of building a dashboard.

## Why Forgejo (evidence)

Self-hosted forge with issues, project boards, pull requests, branch protection with required approvals and protected file patterns, push mirrors and Actions with self-hosted runners ([branch protection](https://forgejo.org/docs/latest/user/protection/), [mirrors](https://forgejo.org/docs/latest/user/repo-mirror/), [runner](https://forgejo.org/docs/next/admin/runner-installation)). Branch protection was the missing piece on GitHub's free plan for private repositories (unit 09). Task text and lab details stay on the home network; a Discord front end stays optional.

## Assumptions and open points

- The primary home-lab remote moves to Forgejo, with a push mirror to GitHub as an off-site copy: this changes where the user (and the agent) push; the move waits for the user's go.
- L1–L2 still wait on the independent security review of unit 09; the Forgejo runners add a trust boundary (untrusted PR runner, trusted deploy runner holding the vault) that the same review must cover.
- L3–L4 (canary, rollback, restore drill, kill switch) are unit 10, not built.

## Update 2026-12-09: end state is a dark factory; who goes through review

User: "Maybe I would review it - but later the factory should be fully dark/autonomous." The user reviews the L1–L2 guards first ([checklist](../../lab-guard-review.md)); the target is no human in the loop. Route there (agent proposal): the human approval on merge is the first rung, then replaced class by class by required status checks (tests, check-mode diff, benchmark not worse, canary health) and a gate account that approves only when they pass; the user stays the only one who can change protected files and the guards themselves.

Who pushes where today: the user and the agent (Claude, or Codex under the user's account) push to `main` directly as `gradrix` (standing authorisation of 2026-12-08); only the factory's local models go through branches, pull requests and review. Only home-lab moved to Forgejo; gflo stays on GitHub (public), other repositories unchanged.

## Update 2026-12-09 (user answers)

- Control plane: a custom mesh-only page (all services and hosts, health, usage, who deployed; factory state; Kanban
  of issues with a new-task form), built **by the factory** as its first project through the PR path (user chose this
  over Forgejo board + Grafana and over Claude building it). Spec: Forgejo `gradrix/control-plane` issue #1.
- Trusted controller and the untrusted PR runner both on acer; the runner is a KVM VM with no LAN, mesh or acer
  access (home-lab `forgejo_runner.yml`).
- The node-2 → rig `gpu-jobs` root login and its crackbox GPU cron were removed (user: leftover proof of concept).

## Planned: read-only infra view for the factory (2026-12-09, user asked; agent design, not built)

Roles that plan or build home-lab work get a read-only view of the live lab: the home-lab repository (inventory,
host_vars, roles; the vault stays a placeholder), Prometheus queries (which services are up, resource use, alerts) and
the Forgejo API (issues, PRs, deploy history). No shell on hosts, no secrets, no write path besides issues and PRs.
The view and the web tools are never given to the same role, so lab details cannot leak into web searches.

Scope (agent default, 2026-12-09): the factory may analyse, change and remove any home-lab service, not only its
own, always through a PR. A PR that removes a service or anything holding data (volumes, databases, media paths,
backup jobs) is labelled `destructive`, states what data goes and where its last backup is, and needs an explicit
owner approval; it never merges on a standing rule. Analysis is read-only and reports as issues.

## Owner experience (2026-12-11)

User: "would it be not very intuitive to control it via Forgejo issues? ... will I need to do a special training?" Choice
(agent proposal, under the user's "Sure, do it" for the factory building its own overview): Forgejo is the backbone
(record, permissions, review and merge), not the place the owner has to work. The owner does three things, in plain
language, with no commands or labels to learn:

| Action | Where |
|---|---|
| **Ask** for something | the control plane's form (control-plane#1), until then Forgejo's "New issue" with one template that sets the labels |
| **Answer** a question from the factory | a reply in the thread (web, phone or email) |
| **Approve** a result | the pull request's merge button, after a preview link and a short plain summary |

The factory reports in the thread in plain words at each milestone (understood the request; plan of N steps; step k
done; ready for review with preview; deployed or rolled back) and pings the phone (ntfy) only when it needs the owner
(a question, an approval) or is done. Labels stay for machines and boards. The first thing the factory builds through
this path is control-plane#1 itself (services, factory and board in one window, with the request form), which replaces
Forgejo's UI for everyday use.
