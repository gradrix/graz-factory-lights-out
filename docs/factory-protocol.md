# Factory protocol: talking to the factory through Forgejo issues

The factory has no API of its own. Every request, reply, question and state change lives in a Forgejo issue, so any
client that can use Forgejo works the same way: the Forgejo web UI, its mobile view, email replies, the control-plane
pane (gradrix/control-plane issue #1), or a script. The controller (`ops/controller/issues.sh` on acer) is one reader
and writer of this protocol, not its owner. Decision record: `docs/decisions/product/005-forgejo-control-surface.md`.

## Where

Any repository on `https://git.ts.vpn.lmgx.site` with the topic `gflo-factory`, on which the `factory` account is a
collaborator. Adding a repository needs no code change: set the topic, add `factory` (write), add the labels below,
and require the status `trusted/paths` on `main` (with patterns in `ops/controller/pathguard.sh`).

## Requests

An open issue with the label `factory` plus one kind label. The owner normally files it with the issue template "Ask
the factory" (`.forgejo/ISSUE_TEMPLATE/ask.yaml`): one dropdown and one text box; the template sets `factory`, and the
controller adds `question` or `change` from the dropdown answer ("An answer to a question" / "Something changed or
built") when no kind label is set:

| Label | Meaning | Status |
|---|---|---|
| `question` | Answer in the thread; reads the factory repositories' `main` (vault emptied) | live (v1) |
| `question` + `web` | Answer from the web (research zone), without lab access | live (v1) |
| `change` | Change existing code or infra: plan, branch, PR linked in the thread | built in the background (unit 23c, 2026-12-11): `building`, then the pull request (`reply`) or `stuck` |
| `app` | New app or service, same path as `change` | next (v2) |
| `factory-proposed` | Opened by the factory itself (a proposal after it used a live app, unit 30 slice D); waits for the owner: remove the label to have it built, close the issue to drop it. Low-risk proposals (display only) are filed without it and built on their own, at most one a day per repository | in use |

The issue title and body are the request. A comment from anyone but `factory` is a follow-up: the factory answers
again.

## State

Labels, so boards and lists can filter on them:

| Label | Set by | Meaning |
|---|---|---|
| `working` | factory | a run is in progress |
| `stuck` | factory | the last run failed; the reason is in the thread; a new comment retries |

Every factory comment starts with a machine marker on its first line, `<!-- gflo:KIND -->` (invisible in Forgejo's
rendering):

| KIND | Meaning |
|---|---|
| `reply` | an answer or result; the request is waiting for the owner |
| `ack` | accepted, work starting now ("Got it") |
| `queued` | accepted but waiting (for example the GPU is busy with a benchmark) |
| `building` | a change or app request is being built on the rig; carries the run id `REPO-N/TIME` in its footer, said once per owner message |
| `later` | (until 2026-12-11) a change request the factory could not build yet; old notes only |
| `stuck` | failed: a plain sentence, the error tail folded under "Technical details" |
| `note` | anything else (also assumed for factory comments without a marker) |

An issue waits for the factory when the latest owner message (the body, or a later comment) is newer than the latest
`reply` or `stuck`. A reply ends with a footer naming the model, role, tools, tool calls and seconds.

## Guarantees

- Replies come from the `factory` account only; owner actions (merge, approve) stay with `gradrix`.
- Factory changes arrive as pull requests; `main` accepts them only with the owner's approval and a passing
  `trusted/paths` status (`docs/lab-guard-review.md`).
- The controller holds a lock: one run at a time; a `working` label left by a crash is cleared on the next pass.
- Polling every 2 minutes (systemd user timer `gflo-issues`); a Forgejo webhook can replace the timer without changing
  the protocol.

## Owner notifications

Decision 005, "Owner experience": every milestone is a comment in the thread, said once per owner message. The phone
(ntfy) gets only two kinds of message, each opening the issue: "Answered: TITLE" (default priority) and "Needs you:
TITLE" (high, a run failed; a reply retries). No progress pings.

## Live lab view

For questions answered from the lab, the controller writes `lab-now`, a read-only snapshot of the lab's live state
(`ops/controller/infra_snapshot.sh`: services, alerts, hosts, certificates, the GPU rig, open issues, pull requests,
checks), next to the repository snapshots. Its queries are fixed in the script; the model reads files and cannot ask
Prometheus or Forgejo anything itself.
