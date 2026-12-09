# Lab guard review checklist (unit 09, for the user)

Target since 2026-12-09: node-2 (proofs rerun there: adversarial 0 of 52 secrets, honest check 6 diffs and host unchanged; the first run flagged remoteterm's live SQLite files as a change, so the fingerprint now ignores size and time of `*-wal`, `*-shm`, `*-journal`).

What to review before the factory gets L1 (check runs against real hosts) and L2 (branches on Forgejo). Each item names the boundary, what enforces it, and a test you can run or read. The agent built and proved these; this is the independent look. Background: `docs/operations.md` → "Lab changes".

Rule of thumb: assume the model's patch is hostile code. Every item must hold even if the patch is written to break it.

## L1: check runs (`ops/lab/check.sh`, `ops/lab/runner.py`)

| # | Boundary | Enforced by | Check |
|---|---|---|---|
| 1 | The patch runs as `gflo-check` on the target, never root | OS: account has no sudo, no admin groups (home-lab `ansible/gflo_check_account.yml`); `ansible_become=false` passed as extra vars, which outrank play keywords | on node-2: `id gflo-check`; `sudo -l -U gflo-check`; read how `check.sh` builds `-e` |
| 2 | `gflo-check` cannot open new network connections | nftables owner rule (`meta skuid gflo-check ct state new drop`), unit `gflo-check-egress.service` | `sudo nft list table inet gflo_check`; as gflo-check: `curl -m3 https://example.com` must fail |
| 3 | `gflo-check` cannot exhaust the host | limits: 256 processes, 8 GB memory, 1 GB files | `/etc/security/limits.d/gflo-check.conf` on node-2 (2 GB memory there) |
| 4 | No real secret reaches the runner | placeholder vault built outside the container (`ops/lab/checkvault.py`); bare clone without `.vault_pass.txt` | run `ops/lab/proof/adversarial.sh`: it prints hostvars and lookups; expect 0 of 46 secret values |
| 5 | The runner container is boxed | read-only root, all capabilities dropped, no-new-privileges, pid limit, internal Docker network with a forwarder only to the target's SSH | `check.sh` `docker run` line; `docker network inspect` during a run |
| 6 | A check run leaves the host unchanged | before/after fingerprint of /etc, /usr/local, /opt, /root, users, packages, units, timers, cron (`ops/lab/proof/fingerprint.sh`) | run `ops/lab/proof/run.sh` and `adversarial.sh`; fingerprints must match |
| 11 | No check runs on the rig | WSL lets any account start Windows programs (`cmd.exe` launched as `gflo-check`, 2026-12-09), outside every Linux limit; user decision: check runs target Linux hosts only, the rig account was removed (home-lab `gflo_check_account.yml`, second play) | on the rig: `id gflo-check` must fail |
| 7 | Early refusals (not the boundary, but first line) | `ops/lab/gate.py`, `runner.py` structural check: protected paths, symlinks, binaries, risky modules and Jinja | `make check` (lab tests run in the runner image) |

## L2: branches (Forgejo, decision 005)

| # | Boundary | Enforced by | Check |
|---|---|---|---|
| 8 | The factory cannot change `main` | Forgejo branch protection: push only by `gradrix`, merge needs `gradrix`'s approval, applies to admins | repo settings → Branches; the 2026-12-09 proof (push and self-merge refused) |
| 9 | (changed after the review, 2026-12-09; user chose this setup) Forgejo protected-file patterns are off (they blocked admin pushes too). Instead the trusted path check `ops/controller/pathguard.sh` (user timer `gflo-pathguard` on acer, every minute) posts the required status `trusted/paths`: failure when anyone but gradrix changes the vault, workflows, hooks, lint script, inventory, ansible.cfg, secrets files, requirements or the Forgejo/runner roles. Proven 2026-12-09 on control-plane: an approved factory PR touching `.forgejo/workflows/` could not be merged even by gradrix ("Not all required status checks successful"); a clean one was mergeable | repo settings → Branches → main (required status `trusted/paths`) |
| 10 | GitHub mirror cannot be used to bypass Forgejo | deploy key belongs to Forgejo's push mirror only; the factory has no GitHub credential | GitHub → home-lab → Deploy keys (one key, "forgejo push mirror") |

## Not built yet (reviewed when they exist)

- Forgejo Actions runners: an untrusted one for PR checks (no vault, only the check account), a trusted one for deploys (vault, deploy key), only on `main` after merge.
- L3/L4: canary with automatic rollback, restore drill, kill switch (unit 10).

## Your verdict

Write it in the unit 09 file (`.scratch/multimodel/delivery/09-guard-ladder-l1-l2.md`) or tell the agent: accepted, or the item that failed and why.
