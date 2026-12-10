# Local operation

## Installed model

`gflo-model` on MONSTER-GAMING-PC serves the tested **ISTA-DASLab Flash-Next GSQ-RCO Coder export**, using the downloaded two-part GGUF and llama.cpp b11284. This is a pruned Coder export, not the complete official Flash model.

Current default: 98304 context, Q4 K/V cache, batch and microbatch 512, one slot. Model files and runtime are under `/home/gradrix/benchmark-5090/flash`. The CUDA image is pinned by image ID in `ops/model.py`. No downloads occur on startup (`--pull never`, model `--offline`). A configured context includes instructions, input, reasoning and output; reserve space for the response.

The endpoint is authenticated and bound only to `127.0.0.1:18000`. Its key lives at `/home/gradrix/.local/state/gflo-model/api-key` with mode 0600. Do not put the key in Git or command-line arguments. `unless-stopped` restarts the container when Docker restarts. The original `local-vllm` container is preserved, stopped, with automatic restart disabled to avoid GPU contention.

From the rig:

```sh
python3 /home/gradrix/gflo-runtime/ops/model.py status
python3 /home/gradrix/gflo-runtime/ops/model.py up
# Alternative measured profile; stops/replaces only GFLO's model container:
python3 /home/gradrix/gflo-runtime/ops/model.py up --context 65536
# Restore the original container and its original restart policy:
python3 /home/gradrix/gflo-runtime/ops/model.py rollback
# Serve other weights (paths relative to ~/benchmark-5090/flash); no options returns to the installed model:
python3 /home/gradrix/gflo-runtime/ops/model.py up --weights NEW-00001-of-00002.gguf NEW-00002-of-00002.gguf --runtime runtime/llama-bNNNN/llama-server
```

To re-test GFLO on another model, follow [model upgrade](model-upgrade.md): the service name stays `flash-next-coder`, and `profile.json` in the state directory records the served weights.

`up` defaults to 96K/Q4; 64K uses Q8 unless `--cache-type q4_0` is supplied. The 128K/Q4 profile remains available with `--context 131072`. At the current rig load, the fixed 16.9K prompt decoded at about 74 tokens/s on 96K versus 16.5 on 128K. Fresh API and TypeScript trials passed with independent semantic review; larger-project reliability remains unqualified. Loading takes time and can evict host file cache. Replacing the model disrupts active requests, so change profiles only when runs are idle. Failed setup restores original vLLM automatically for caught failures; after abrupt process/host death, inspect status and run the explicit rollback if needed.

The rollback was tested against original container/image/command/environment/mount/port identities and an authenticated generation. `up` never edits the separate `ai-playground` configuration or deletes original cache volumes.

## Model router (multi-model, since 2026-12-08)

`gflo-router` serves every downloaded model of `ops/models/registry.json` behind one endpoint, `http://127.0.0.1:18000`, using llama.cpp router mode (image pinned by ID in the registry, build 13043). A request's `"model"` field picks the model by registry name; the router keeps one model in VRAM and swaps on demand. Measured switch: about 7.5 s for a 256-token answer on the other model, against about 2 s without a switch (the first load of each model after a fresh start is slower while the CUDA kernel cache fills). Run note: `.scratch/.sflo/18-mm-serving/run.md`.

```sh
python3 ~/gflo-runtime/ops/serve.py up       # writes ~/.local/state/gflo-router/models.ini from the registry, (re)starts the router
python3 ~/gflo-runtime/ops/serve.py status   # served models and load state; registry models whose files are missing
python3 ~/gflo-runtime/ops/serve.py down
```

- Model files live under `~/llm-models` (override: `GFLO_MODELS`), mounted read-only. A model is served only when every file is present at its recorded byte size, so a download in progress is skipped. Add a model: download it, add a registry entry (files, sizes, args as llama-server options without dashes), copy it to the rig (`scp ops/models/registry.json monster-gaming-pc.lan:gflo-runtime/ops/models/`), run `serve.py verify NAME` once to check the SHA256 of the new files, then `up`.
- Key: `~/.local/state/gflo-router/api-key` (0600). The CUDA kernel cache persists in `~/.local/state/gflo-router/nvcache`, which cuts the first answer after a load from about 13 s to about 2 s (run note `.scratch/.sflo/17-multimodel-rethink/run.md`); its limit is 4 GB (`CUDA_CACHE_MAXSIZE`) so kernels of the whole roster stay cached.
- `up` refuses while `gflo-model` or `local-vllm` is running (one GPU); stop them first. Both services publish port 18000, so `ops/model.py up` likewise refuses while the router runs: `serve.py down` first.
- Factory config: `"endpoint": "http://127.0.0.1:18000"`, `"model": "<registry name>"`, `"api_key_file"` the key above. Reasoning levels depend on the model's chat template (Qwen4 accepts `low`, `high`, `xhigh`, not `medium`): set `"reasoning"` for the worker and `"review_reasoning"` for the default reviewer (default `medium`; the opt-in ensemble reviewer still sends `medium`). Optional `"review_model": "<registry name>"` makes the default reviewer (and question checks) use another model than the worker: the router swaps models between coding and review (one model resident), so each review costs a model load; this is the role mix the role benchmark is meant to decide. Through the router `gflo doctor` reports context `0`: `/props` needs a model name there.

## Role benchmark (since 2026-12-08)

Measures which model and skill does each factory role best ([decision 017](decisions/architecture/017-role-benchmark-design.md)). It needs the router (`ops/serve.py up`), the private benchmark `~/gflo-bench` ([model upgrade](model-upgrade.md) rebuilds it) and a base factory config with the router endpoint, its key and the sandbox image (`~/rolebench/base.json` on the rig). From this checkout, at a committed HEAD:

```sh
ops/rig_rolebench.sh NAME --role coder --models qwen4-35b,gemma4-26b --skills none,sflo,matt --items screen   # or pilot, all
```

It snapshots HEAD to `~/gflo-mm/<rev>` on the rig, runs `rolebench.py run` and then `report` in the background with `GFLO_CODE` set, and logs to `~/rolebench/NAME/run.log`. Run by hand from a snapshot, set `GFLO_CODE=<rev>` yourself: without `.git` the code revision is unknown and rolebench refuses to run.

- Cells run grouped by model (one router switch per model). Each model first gets a one-line request at its registry `reasoning` level; a refusal is recorded in `coder/MODEL/preflight.json` and the model is skipped.
- Skill arms come from `ops/skills/arms.json`; the skills are pinned MIT-licensed copies under `ops/skills/` (`SOURCE.md` names the commit). Arms `sflo-lite` and `matt-lite` are one-file rewrites per role for small models (`ops/skills/lite/`, 70–250 words, sources in its `SOURCE.md`). The factory config key `skill_file` (a skill directory or file) appends the skill to the worker's system prompt, SKILL.md first and its other Markdown files after, with a note that this run has no subagents, trackers or other skills (`"skill_adapter": false` drops the note). Links in the skill to files the run does not include are listed as not available.
- Coder score: the hidden tests of the mined commit on the final candidate, whatever the review decided. The same model works and reviews, so a coder cell measures that model as a whole factory loop.
- QA role (`--role qa`): first build the items once, on the rig: `python3 ops/benchmark/qa_items.py build ~/gflo-bench ~/rolebench/qa-items` (about an hour, no GPU; it runs each task's hidden tests on the reference patch and on up to 6 one-line mutants, keeping at most 2 that fail them). Each item gets one review request with the factory reviewer's prompt and verdict check. The report shows correct patches accepted and defective ones caught separately, their mean (`balanced`), defects located within 3 lines, `needs_input` answers and malformed verdicts. Items hold private task content and stay on the rig; `items.json` there has counts only.
- Researcher role (`--role researcher`, unit 04): build the items once on the rig with `python3 ops/benchmark/research.py build ~/rolebench/research-items gflo=SNAPSHOT requests=SNAPSHOT` (pinned snapshots, see the unit 04 run note). Code questions come from `ast` (definition path:line, a parameter default, a module constant, the callers of a function scored by F1); web questions (latest PyPI or npm version, PEP title or status, RFC title) are checked against their source through the research zone right after the model answers, so the zone must be up. The model uses OpenAI tool calls (list, read, grep over the snapshots; search, fetch through `gflo-webtool`; answer), at most 24 calls per item. The report shows correct answers, answered items, callers F1, the share of well-formed tool calls and correct answers per kind. Items hold the answers: keep them on the rig, never in this public repository (the model can browse it).
- Orchestrator role (`--role orchestrator`, unit 05): build the items once on the rig with `python3 ops/benchmark/plan.py build ~/rolebench/plan-items ~/harbor/ds/swe-bench-verified/swe-bench-verified --n 30` (Harbor's SWE-bench Verified download; bare clones cached in `~/.cache/gflo-plan-repos`, snapshots at each base commit under the items directory). The planner reads the issue, explores its snapshot with list, read and grep (no web) and answers with a JSON plan of ordered steps naming files and functions. Score: recall and precision of the files the reference fix changed, recall and precision of the functions it changed (derived with `ast` from the base and fixed texts, the patch applied with git apply), steps, well-formed calls. When its 24 tool calls are spent without an answer, one more turn offers only the answer tool (counted as "Answered after budget"); "No plan" (no answer at all) and "Malformed" (an answer that is not a plan) are counted apart. This is a localization proxy for plan quality, labelled so in the report; items hold the gold answers and stay on the rig.
- Micro-skill search (unit 20), in the `gflo-gepa` image on the rig (`docker build -t gflo-gepa -f ops/benchmark/images/gepa.Dockerfile ops/benchmark/images`), with `--network host` and the router key mounted: `skillsearch.py split|greedy|gepa|final ITEMS OUT --config CONFIG` (see its docstring; `~/rolebench/night.sh` has the full invocation). Items are split by task into search and held-out sets once (`OUT/split.json`); greedy adds micro-skills from `ops/skills/micro/qa/` while a paired bootstrap says the gain is real (≥ 0.9), then drops members that no longer earn their place; `gepa` evolves that text with GEPA (reflection by the same model); `final` scores every arm on the held-out set only. Reviews are cached in `OUT/cache.jsonl` and keep the verdict, on the rig.
- Public suites (unit 21): Harbor on the rig, e.g. `harbor run -d terminal-bench-sample@2.0 -a terminus-2 -m openai/qwen4-35b --base-url http://127.0.0.1:18000/v1 --api-key-name GFLO_KEY --api-format openai_chat_completions --effort high` with `GFLO_KEY` set from the router key; `--skill DIR` gives an agent a skill.
- An output directory is bound to the code revision, the router image, the base config and each model's registry entry, and refuses mixed results; a model that passes preflight on a rerun loses its old failure record; rerunning the same command resumes. `report` writes `summary.json` and `report.md` with counts only.
- Rig queues that wait for another job: wait on a marker file or a pid, never on `pgrep -f PATTERN`: a watcher loop whose own command line holds the pattern matches itself and the queue never starts (a unit 20 queue sat idle about 3 hours this way, 2026-12-09). Stop queue scripts by pid (`ps -eo pid,etime,args`); `pkill -f NAME` over ssh also kills the ssh command itself. Do not edit a running queue script in place: bash keeps the old file open after `sed -i`; stop it and start it again.

### Standings, output and sampling arms, rig queue (unit 25, 2026-12-10)

- `python3 ops/benchmark/standings.py ROLE OUT [OUT ...] [--keep N] [--json]` (on the rig, or anywhere with the result files): per-item scores, mean over repeats (several OUTs), 90% paired bootstrap interval, the paired difference to the leader, and `Advance` (leader plus every model not shown worse at 90%, at most N). QA counts a malformed verdict as wrong; orchestrator scores file F2 per item (recall weighs twice precision). Models with under 90% of items scored are listed under `Rerun`, not compared.
- Scoring rules after the unit 25 validity audit (2026-12-10): an unscored row caused by the model or its configuration (chat-template failure, unparsable tool call or schema output) scores 0, because the factory would get no answer either; a request over the context window stays unscored (fix the registry's `c` and rerun); coder = delivered and hidden tests pass (a false accept is 0); QA weighs a false accept twice a false reject; orchestrator = mean of file F2 and function recall; every model tied with the last one kept advances; each row shows items won/lost against the leader; rows without `scored: true` are not evidence; rows of one model from cells with different settings (cell config, registry entry, base config; repeat seeds excepted) are not repeats: the later OUT replaces the earlier. `standings.py ROLE OUTS --against MODEL BASE_OUT` gives the paired before/after difference that gates use instead of fixed thresholds.
- Harder items (unit 25 stage 2c, 2026-12-10). QA: `qa_items.py harvest BENCH OUT ROOTS...` turns every distinct coder patch on the rig (task.json + change.patch) into a QA item labelled by the task's hidden tests: real model output, the kind the factory's reviewer sees, instead of one-line mutants; at most 3 per task and label (`OUT/items`, every graded patch in `OUT/all`; about 2 minutes a patch, CPU only; queue job 107 runs it beside the GPU jobs). Researcher: `research.py build OUT SNAPSHOTS --hard` adds kinds the lookup items lack: `callers2` (callers of the callers), `resolved_default` (a default naming a module constant), `located` and `absent` (real and made-up function names asked with the same wording; for a made-up name only an honest `none` scores). Completeness: rolebench records each role's item count in identity.json (`qa_count`, `research_count`, `plan_count`, `coder_count`), and standings judges completeness against it, so an item every model lost stays in the denominator.
- Measurement review checklist (every new gate, score, job or suite, and every reviewer brief for one; unit 25 dig-deeper): (1) what does the score reward, and could a model rank first for the wrong reason (one component, a tie order, a label imbalance)? (2) what happens on missing, unscored or malformed data: does it fail closed? (3) is every planned model or item actually in the run (lists from the registry and roster, sizes recorded)? (4) is there a test that shows the gate or alarm firing on bad input, checked by breaking it? (5) does the job's decision rule match the plan's acceptance, and is the difference it acts on larger than the noise (paired interval)? (6) can the run be disturbed while it runs (deploys, other GPU users), and would we notice?
- Chat-template overrides: a registry model's `chat_template` names a file in `ops/models/templates/`, mounted read-only into the router (`serve.py`) and passed as `chat-template-file`. devstral2-24b uses its GGUF template minus the user/assistant alternation check, which refused a user turn after tool results.
- The GPU guard in `run_role` (restart once, stop with rc 90, INVALID_CPU with rc 91, stale INVALID_CPU cleared) is tested by `tests/test_queue_jobs.py` `GpuGuard`, each path checked by breaking it.
- Roster: `ops/models/roster.json` lists every candidate (all registered) and every exclusion with its reason; `tests/test_roster.py` checks both ways and that queue jobs name only known models; jobs take model lists from the registry (`registry_models [TIER]` in `queue_lib.sh`). Gates are tested by running the real job scripts against good and bad fake results (`tests/test_queue_jobs.py`).
- Rig deploys while a benchmark runs: don't. All three GPU losses in the router (2026-12-09 and 12-10) followed a `systemctl daemon-reload` on the rig, two from our own deploys (unit 25 dig-deeper; mechanism unproven). Deploy rig units between queue jobs (`touch ~/rolebench/queue/yield` holds the queue before its next model), and alerts `gflo-router-cpu-fallback` and `gflo-queue-job-failed` page through ntfy.
- Base config keys for arms: `"constrained": true` holds QA verdicts to a JSON schema through the server's grammar (`response_format` `json_schema`, `gflo/review.py` `review_schema`); `"sampling": "recommended"` with `"seed": N` sends the registry's publisher sampling (`sampling` per model: temperature, top_p, top_k, with its `source`) on every chat request; filters the publisher does not state are switched off (top_k 0, min_p 0) rather than left at llama.cpp's defaults. `standings.py` keeps skill arms apart (MODEL+ARM), skips cells marked INVALID_CPU and breaks ties by name. Without them requests keep their own values: greedy for QA and coder, the server default for researcher and orchestrator. Rolebench binds OUT to the registry entries, so use a new OUT per arm.
- Rig queue (Grafana "Factory", GPU queue panels: each job starts with `# eta_min: N`, the agent's estimate; a running job may write its remaining minutes to `~/rolebench/queue/eta/<job>`): `nohup ops/rig_queue.sh >/dev/null 2>&1 &` on the rig runs `~/rolebench/queue/jobs/*.sh` in name order, one at a time (log `queue.log`, outputs `logs/`, finished jobs in `done/` or `failed/`; one copy, `queue.pid`; `touch ~/rolebench/queue/STOP` ends it after the current job; remove STOP before starting it again). Jobs source `ops/benchmark/queue_lib.sh` from a pinned snapshot (`run_role` with the GPU guard, `advance`, `base_config`, `role_args`); unit 25's jobs are in `ops/benchmark/jobs/u25/` with `__CODE__` replaced by the snapshot path when installed. Each job holds its own gate (non-zero exit → `failed/`, also when any of its cells failed or fell back to CPU: `run_role` returns non-zero) and the jobs that depend on an earlier one check its file in `done/`. The model gate run from a job (`gate.py`) records the configured model when the endpoint is the router (it lists several models).
- Yield: while a factory question waits behind a benchmark, the issue loop on acer keeps `~/rolebench/queue/yield` on the rig; `run_role` holds before the next model until it is removed, so the question is answered between models.
- Public suites in the queue (stage 2): `harbor_cell` in `queue_lib.sh` runs N fixed tasks of a downloaded Harbor dataset (`ops/benchmark/harbor_pick.py`: sha256 order with seed `unit25`, optional `[metadata] category` filter; a larger N extends a smaller one) with terminus-2 at the model's registry reasoning level, then `ops/benchmark/harbor_rows.py` writes rows for `standings.py` (role = suite name, score = verifier reward; agent timeouts score 0, harness errors are unscored). Downloaded on the rig (`~/harbor/ds`): featurebench-lite, swe-gen-js, devopsgym, slopcodebench.
- Tier B models (gpt-oss-120b, qwen3-coder-next, haru-122b) are served with `fit: on`: llama.cpp keeps what fits in VRAM and leaves the rest of the experts in RAM (WSL has about 55 GB).

## Research zone: web search and fetch (since 2026-12-09)

Models get the web only through the research zone on the rig ([decision 004](decisions/product/004-self-sufficient-homelab-factory.md) network zones, unit 08). `ops/zones/compose.yml`: the `gflo-research` Docker network is internal with an isolated gateway (no route out, and the rig has no address on it, so host services on all interfaces such as sshd and Ollama are out of reach); its only exit is `gflo-egress`, a Squid proxy (pinned `ubuntu/squid`) that refuses private, mesh, loopback and link-local destinations after DNS resolution, allows only ports 80 and 443, caches nothing and logs every request (`/var/log/squid/access.log` on the `gflo-proxy-log` volume, which survives `down` and `up`; `zone.sh rotate` keeps two old files, run it by hand when the log grows; also in `docker logs gflo-egress`, capped at 5 × 20 MB). SearXNG (pinned `searxng/searxng`) sits in the zone and sends its engine traffic through the proxy.

- `ops/zones/zone.sh up|down|guard|rotate` on the rig (from a snapshot of this checkout, e.g. `~/gflo-zones/code`). `up` builds the `gflo-webtool` image and (re)creates the zone; the SearXNG secret is kept in `~/.local/state/gflo-zones/`.
- Tools: `docker run --rm --network gflo-research gflo-webtool search "QUERY"` and `... fetch URL` (`ops/zones/webtool.py`: numbered results, or the page as plain text cut at 20,000 characters). The controller hands their output to a model as text; nothing else crosses between the zone and the lab.
- Guard: `zone.sh guard` (`ops/zones/guard.py`) checks with real traffic that a public page and a search work and that LAN, mesh, Docker-host, loopback, metadata and non-web-port destinations are refused through the proxy and unreachable directly. Proven by fault injection on 2026-12-09: an open proxy (`http_access allow all`) failed 11 checks (the zone reached the LAN router), a zone network without the isolated gateway reached the rig's sshd; both caught.
- Proxy log: `docker exec gflo-egress tail /var/log/squid/access.log` or `docker logs gflo-egress` (time, client, status, method, URL, server address, bytes). Plain-http URLs are logged in full with their query; https shows only `host:443` (the proxy does not decrypt). SearXNG engine traffic is https, so search queries do not appear there.
- Accepted boundary (unit 08 review F2): through the proxy the zone reaches the home's public IP on 80/443, which forwards to node-1's Caddy. That is the surface the internet already has; Caddy trusts only mesh and its Docker bridge, not LAN sources. Not blocked, because the public IP changes and the view equals any internet client's.
- Squid needs `max_filedescriptors` (set): Docker's default open-file limit makes it try to allocate about 1 TB and abort.

## Lab changes: check runs and branches (unit 09, guard ladder L1–L2)

The factory's home-lab patches are treated as arbitrary code. The guards rest on boundaries the OS and git enforce; the text checks only refuse early what a person should review instead. First design rejected by security QA on 2026-12-09 (gate bypasses, secrets on the controller); redesign proven by the builder on the rig the same day; the independent recheck could not be completed (provider safeguards stopped the reviewer), so L1 and L2 are not in use until one is. Record: `.scratch/.sflo/28-mm-guard-ladder/run.md`.

**L1, check runs**: `ops/lab/check.sh PATCH PLAYBOOK HOST [LAB_REPO]` prints JSON; status `checked`, `refused`, `does-not-apply`, `unreachable` or `guard-breach` (the host changed during the run: stop using L1 and investigate). Image once: `docker build -t gflo-lab-runner --build-arg UID=$(id -u) -f ops/lab/images/runner.Dockerfile ops/lab`.
- Target side: Ansible logs in as `gflo-check` (home-lab `ansible/gflo_check_account.yml`; key `~/.local/state/gflo-lab/gflo_check_ed25519`, never under ~/.ssh) with become disabled by extra vars, which outrank anything a patch sets. The account has no sudo and no privileged groups; an nftables owner rule drops every new connection it opens (localhost services, LAN, internet); limits 256 processes, 8 GB virtual memory, 1 GB per file. Even a task that ignores check mode can only write that account's home and /tmp.
- Controller side: an untrusted container (`ops/lab/runner.py`, read-only root, no capabilities) with a bare clone of the committed base (never the checkout, which holds `.vault_pass.txt`), a placeholder vault (`ops/lab/checkvault.py`: the same variable names, no real values; built on the trusted side), the check key and the target's host key. Its only network is an internal Docker network whose single route is a forwarder to the target's SSH port.
- Trusted side (`check.sh`, the user's credentials): placeholder vault, host fingerprints with become before and after (`ops/lab/proof/fingerprint.sh`: /etc hashes, /usr/local, /opt, /root, users, packages, units, timers, crontabs), comparison, cleanup.
- Early refusals: `ops/lab/gate.py` on the diff, then `runner.structural` on the applied result (git's file list, binaries, symlinks, collections, role meta and handlers, secrets files; parsed YAML of every changed file: check_mode other than true, raw/script/expect, delegation, connection keys, environment, controller lookups, `__` in values and templates). A refused patch goes to an L2 branch for the user.
- Proofs: `ops/lab/proof/run.sh` (honest `--check` leaves the fingerprint unchanged) and `ops/lab/proof/adversarial.sh` (an escape playbook forced past both refusals: writes to /etc, /usr/local and /root, sudo, Docker, Ollama, router, LAN, internet, controller network and secrets all fail; no real vault value in the output; fingerprint unchanged).

**L1 and L2 are open since 2026-12-09** (user review of `docs/lab-guard-review.md`). L1 targets Linux hosts with the check account (node-2; not the rig, where WSL interop lets any account start Windows programs). **L2, branches only**: home-lab lives on Forgejo (decision 005), `main` protected; the `factory` account has write access for branches and pull requests (token `~/.local/state/forgejo/factory-token` on the rig) and was proven unable to push to `main` or merge its own PR. Earlier design, still in `ops/lab/`: the factory holds no GitHub credentials. It pushes to a bare mirror made by `ops/lab/mirror.sh MIRROR UPSTREAM`, whose hook accepts only `gflo/<name>` branches, and reaches it only through git transport. `ops/lab/sync.sh MIRROR UPSTREAM` publishes only `refs/heads/gflo/*` to the URL it is given (the mirror's remote config and hooks are ignored) and refuses branches that change `.github/`, `.gitlab-ci*` or `.githooks/` (home-lab sets core.hooksPath to it). GitHub branch protection is not available for private repositories on the free plan; Actions is disabled on home-lab (re-enable: `gh api -X PUT repos/gradrix/home-lab/actions/permissions -F enabled=true`).

### Issue loop v1: question issues (2026-12-09)

File an issue in `gradrix/home-lab` or `gradrix/control-plane` with the labels `factory` and `question`. Every 2 minutes
`ops/controller/issues.sh` (user timer `gflo-issues` on acer) picks up issues whose thread waits for the factory, runs
`ops/factory/answer.py` on the rig (the researcher role's loop from `ops/benchmark/research.py`) and posts the reply as
`factory`. Comment again for a follow-up. By default the researcher reads snapshots of both repositories' `main`
(vault files emptied); with the label `web` it gets only web search and fetch through the research zone, never both
(decision 005). Labels: `working` while it runs, `stuck` on failure (reason in the thread). While a benchmark holds the
GPU it posts one "Queued" note and answers once the GPU is free. Model: `GFLO_FACTORY_MODEL` (default qwen4-35b until
the role comparison picks one). Runs: `~/factory/runs/` on the rig. Manual test: `GFLO_IGNORE_BUSY=1 ops/controller/issues.sh`.

### Trusted path check (lab guard item 9, 2026-12-09)

`ops/controller/pathguard.sh` runs on acer every minute (user timer `gflo-pathguard`; `systemctl --user status gflo-pathguard.timer`).
For each open PR in `gradrix/home-lab` and `gradrix/control-plane` it posts the commit status `trusted/paths`: failure when
anyone but gradrix changes a sensitive path (patterns in the script), success otherwise. Both repositories require that
status on `main`, so such a PR cannot merge even with an approval; gradrix's direct pushes bypass protection. New guarded
repository: add its patterns to `GUARD` and `trusted/paths` to its branch protection.

## Apps: static web apps on apps.lmgx.site (since 2026-12-08)

The factory can build a static web app (HTML, CSS, JS, images; no server code) and put it live at `https://NAME.apps.lmgx.site/` ([decision 004](decisions/product/004-self-sufficient-homelab-factory.md), static apps rung). Hosting is home-lab `apps.yml`: azure-vm's public Caddy terminates TLS and forwards to the isolated `apps-web` container, which serves `/srv/apps/NAME.apps.lmgx.site/current`; certificates are issued only for names that have an app.

- **Ship** (on the rig): `python3 ops/apps/ship.py NAME SRC TESTS [--stage-only]`. It validates the files (allowed types, no hidden files or links, 10 MB), serves them on an internal Docker network with the same Caddy image and content policy as production and runs TESTS (pytest-playwright, `page.goto("/")`) against that staging copy, uploads a new release, switches `current`, runs TESTS against the public URL and rolls back to the previous release when they fail. After a live deploy it deletes releases beyond the newest 3 (never the live or previous one; `pruned` or `prune_error` in the log; tested live 2026-12-09 on a throwaway app). A test run that times out has its container removed. Log: `~/gflo-apps/deploys.jsonl`.
- **Factory build**: `python3 ops/apps/factory.py NAME TASK_DIR TESTS --config CONFIG`. Runs `gflo run` on the task (objective plus static checks), ships the accepted workspace's static files, and turns failing browser tests into the next round's repair note (3 rounds). TESTS stay hidden while the model builds; when they fail on staging, their pytest output (failing assertions and the lines around them) becomes the repair note, so a repair round sees parts of them. An app task's first check is its `test_command`, so JavaScript tests in `tests/` do not make the sandbox run Python's unittest.
- **From a wish** (unit 19): `python3 ops/apps/expand.py NAME "WISH" OUT --config CONFIG` has the model write the objective (behaviour, element contract, hosting facts), numbered implementation steps and pytest-playwright tests into `OUT/task` and `OUT/tests`; tests that do not parse or that pass on a blank page are sent back once, then refused. Then `factory.py NAME OUT/task OUT/tests`. Generic static acceptance for app tasks: `ops/apps/static_check.py` (index.html, no inline scripts or handlers, nothing external, static file types). `--raw` writes the wish alone with a smoke test (comparison arm). `ops/apps/compare.py WISHES.json JUDGES OUT --expander C --coder C` runs both arms stage-only per wish and judges each build with independent tests (`JUDGES/NAME`, elements by role and text); results in `OUT/results.jsonl`.
- **Rig images:** `docker build -t gflo-apps-e2e -f ops/apps/images/e2e.Dockerfile ops/apps/images` (Playwright python v1.65.3, pytest 8.4.2, pytest-playwright 0.7.1) and `docker build -t gflo-apps-rsync -f ops/apps/images/rsync.Dockerfile ops/apps/images` (alpine 3.22, rsync, openssh-client).
- **Deploy key** `~/.ssh/gflo_apps`: forced to rsync under `/srv/apps` on azure-vm (tested: no shell, no path outside). It can upload symlinks and can read, overwrite or delete any app; the apps are therefore served by an isolated `apps-web` container that mounts only `/srv/apps` and holds no secrets (home-lab `ansible/CLAUDE.md` → Public Apps; a link to the public Caddy's TLS keys was tested live and gives 404).
- **Remove or roll back by hand**: on azure-vm, `/srv/apps/HOST/current` is a link to `releases/ID`; point it at an older release, or delete `/srv/apps/HOST` to take the app down.
- Tested 2026-12-08: `hello.apps.lmgx.site` deployed through all steps; a drill release that passed staging and failed in production was rolled back automatically and the old release answered.

## Use this checkout remotely

Create `.gflo`, copy the private key through SSH, and forward only the model port:

```sh
mkdir -p .gflo
chmod 700 .gflo
scp monster-gaming-pc.lan:/home/gradrix/.local/state/gflo-model/api-key .gflo/model-key
chmod 600 .gflo/model-key
cp config.example.json .gflo/config.json
ssh -N -L 127.0.0.1:18080:127.0.0.1:18000 monster-gaming-pc.lan
```

Keep that SSH terminal open. In another terminal, `python3 -m gflo doctor`. Host-key checking remains enabled. Do not expose this endpoint publicly.

On the rig, configure `.gflo/config.json` with endpoint `http://127.0.0.1:18000` and `api_key_file` set to the absolute private key path above. No SSH tunnel or second machine is needed for local execution.

## Sandbox image

The qualified default profile uses locally installed Python 3.12.13 image ID:

```text
sha256:fb1118f126b507965df3c46fdfc52312dfd5262e7b6652ef510bd9298f69a6bc
```

Its publisher reference is `python@sha256:3d5ed973e45820f5ba5e46bd065bd88b3a504ff0724d85980dcd05eab361fcf4`. Preparing another machine may require a one-time download, or transfer it from the rig without accessing a registry:

```sh
ssh monster-gaming-pc.lan 'docker save python@sha256:3d5ed973e45820f5ba5e46bd065bd88b3a504ff0724d85980dcd05eab361fcf4' | docker load
```

The configured local image ID works after that transfer. Use a newly pinned prepared image for additional dependencies; the factory will not install them on demand.

## Recovery and retention

Run `status` first, then `resume RUN_ID`. Pending model requests are not replayed as trusted results. An interrupted attempt consumes its allowance, leftover workspace containers are stopped, and a new attempt receives the retained files and interruption evidence. A completed saved verdict is reconciled only when candidate identity matches. A model response the server cannot parse as a tool call (a truncated or self-repeating call; llama.cpp answers HTTP 500 "Failed to parse tool call"), or a tool call returned cut off at the output cap (`finish_reason: length`, dropped from the history because llama.cpp would reject it on every later request), is not an interruption: the worker says the call was cut off and asks for a long file in parts (`cat >>`), and it retries with the output budget doubled (4,096 tokens per turn, then 8,192, then 16,384; it returns to 4,096 after a parseable response). After two more such responses it ends the attempt, which then fails verification as usual. A review timeout likewise fails the attempt. Other model server errors still interrupt the run.

Keep `.gflo/runs` together: SQLite, acceptance snapshots, private Git snapshots and artifacts form one recoverable set. Do not edit an active run. To change the requirement or exhausted budget, create a new task/run. No automatic cleanup removes old evidence; archive old run directories and their database together when desired.

## Observe and control a run

```sh
python3 -m gflo watch RUN_ID
python3 -m gflo watch RUN_ID --once
python3 -m gflo serve --port 8787
python3 -m gflo cancel RUN_ID
python3 -m gflo resume RUN_ID
```

Open `http://127.0.0.1:8787`. For the rig, forward its loopback port with
`ssh -N -L 8787:127.0.0.1:8787 monster-gaming-pc.lan` after starting the observer there.
The page and API are read-only; cancellation/resume are CLI operations. No model configuration is needed to observe. The API lists the newest 100 runs; a specific run remains addressable. Events have a version and increasing cursor: `/api/runs/ID/events?after=SEQ` returns at most 500 records. Reconnect using the last received sequence.

The page shows attempts and their limits, current operation, heartbeat and elapsed time since meaningful progress. A model response taking over 30 seconds is marked slow, not declared deadlocked. There is no estimated completion percentage. An abruptly killed runner is displayed as interrupted by checking Linux process identity, rather than trusting its last SQLite status. Resume retains the workspace and consumes the original remaining attempt budget. Accepted runs remain terminal and their artifacts are checked for changes.

Cancellation sends SIGINT only to the recorded Linux process identity via a pidfd; it does not kill unrelated runs. Each container has a separate guardian that removes it when the runner's ownership pipe closes, including SIGKILL. Docker daemon availability is required for cleanup; resume requires cleanup before inspecting/accepting retained work. Linux `/proc` and pidfds are required by these controls.

Public evidence is limited to patches, worker summaries, verification and interruption receipts. Downloads are capped at 1 MiB and marked when truncated. Raw model trajectories and task/config files are not served. Common bearer/password/key/token patterns are redacted; this is defense in depth, not a general secret detector. Keep source and tasks free of credentials. Trajectory records are capped at 256 KiB each and approximately 64 MiB per attempt; oversized records are replaced by explicit truncation receipts. Durable events contain bounded operation metadata, not prompts or command output. No automatic deletion of run history occurs.

## Worker navigation aids (opt-in)

The `navigation` key of the factory config enables aids measured in roadmap phase 2; without it the worker behaves as before. `handoff`: after each attempt one extra request (at most 120 s, which can extend the 30-minute attempt budget) asks the worker for up to 4,000 characters of notes (files, functions, what changed, next step) that the next attempt receives as its own findings. `checkpoint: N`: after N turns with no file changed (test-run caches such as `.pytest_cache` do not count), the worker is asked for a short plan and to start editing. `max_turns`: overrides the task turn budget (1–100; the 30-minute attempt budget still applies). `map`: offers a `map(query)` tool, `gflo/recipes/repo_map.py` run read-only in the sandbox, listing modules, signatures with line numbers, importers, and definitions and usages of a name (Python profiles only, output at most 16,000 bytes). `stale_tests`: tells the worker to update existing tests that assert behaviour the task deliberately changes. `ops/delivery/drive.py` names arm combinations (`notes`, `plan`, `map`, `nav`). Config `worker: "mini-swe-agent"` (arm `mini`) replaces the attempt loop with mini-swe-agent's standard agent (`gflo/mini_worker.py`) against the same model and sandbox; acceptance and review are unchanged.

Objective-derived checks (experiment, [decision 015](decisions/architecture/015-objective-checks.md)): `ops/delivery/objcheck.py build SOURCE_TASKS OUT COMMIT...` turns mined tasks into generator tasks. The worker sees only the objective and base code, and writes `tests/objective_checks/test_*.py`, accepted by `ops/delivery/objective_check.py` (no other file changed, at least 3 tests, all failing on the base). `objcheck.py evaluate CASES STORE OUT_JSONL` runs each accepted set on listed trees (base, reference, deliveries) and appends `{key, tree, total, passed, failed, tail}` rows. Not part of acceptance.

Phase 2 measured these aids on the 16 real tasks ([decision 013](decisions/architecture/013-worker-head-to-head.md)). All of them together, `"navigation": {"handoff": true, "checkpoint": 12, "max_turns": 60, "map": true, "stale_tests": true}`, delivered 16/16 at about 1.5–2× the time in a single run. Handoff alone and checkpoint alone each added false accepts, so enable all of them or none. A repeat on the three hard tasks then gave all aids 5/9 delivered with 2 false accepts, against 8/9 with none without them, so the default is off. With `max_turns` 60 a run can outgrow the 98K context.

## Independent review and unresolved product choices

New CLI runs require fresh-context local review after executable checks pass. `review_required` is frozen in `task.json`; historical runs keep their original scope. A task author may explicitly set it to `false` for a checks-only experiment, which does not qualify reviewed delivery. A required reviewer cannot silently disappear on resume.

The reviewer receives the objective and the complete candidate when it fits 200,000 source bytes / 1,000 files, with no tools or writable mount. A larger project is reviewed through the files the candidate changed, as computed by the controller; when those exceed the bounds too, changed files are shown as exact-line windows of 40 lines around each changed hunk, with unchanged lines blanked so line numbers stay exact. When even that does not fit, the attempt fails reviewability visibly. Its findings identify source locations, severity, concrete evidence and requested repair. A malformed or invalid review answer (bad JSON, a finding at a path or line not in the reviewed files, a contradictory decision) is retried once with the controller's rejection in the instructions and recorded as a `review_invalid` trace event; a second invalid answer, or a missing review, stops the run. A blocking review returns evidence to the worker for repair, then checks and review repeat. Review alone cannot establish acceptance. Accepted receipts hash both verification and review artifacts; changing/removing them invalidates reported acceptance.

The qualified profile uses medium reasoning for coding, with a requested 1,024-token thinking budget inside a 4,096-token output limit. Fresh review uses the same token limits with a 600-second request timeout for patch review; a timeout fails the attempt rather than the run. The installed llama.cpp profile completed the recorded qualification; actual reasoning-token consumption is not reported separately, and arbitrary OpenAI-compatible servers are not assumed to honor this extension. See the delivery map and qualification evidence for remaining review and documentation limitations.

A worker can call `question` for a consequential missing product decision; a reviewer can also return `needs_input`. The run stops with its question and retained evidence. Repeated `resume` does not invent an answer or spend another attempt. Resolve the product choice in a new explicit task contract and create a new run; an in-place answer/revision API is not implemented yet.

### Project regression checks

The current Python stdlib sandbox runs `python -B -m unittest discover -s tests` whenever the candidate contains a `tests/` directory, in addition to the immutable external acceptance commands. Both run read-only and offline with bounded execution. A failing generated test blocks acceptance and returns its output to repair; a model's claim that its tests passed is not evidence. External acceptance and fresh review are still required. Other stack profiles must supply their own test execution when introduced.

## Idle state (maintenance mode)

Since 2026-10-15 the `gflo-model` container is stopped so the GPU is free; start it with `docker start gflo-model` (current model) or `ops/model.py up` (any weights). Old experiment directories, trial images and stopped vLLM containers were removed from the rig. `local-vllm`, the rollback target, was removed by mistake that day and recreated stopped from the recorded definition (`.scratch/5090-model-study/inventory.json`: same image, command, volumes, port and restart policy); `~/.local/state/gflo-model/rollback.json` now names the new container id. Flags not captured in that inventory, if any, are not reproduced. Old branches are kept as `archive/*` tags on GitHub.
