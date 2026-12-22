# Local operation

## Model server: vLLM (since 2026-12-15)

One model, qwen4, served by vLLM on the rig: container `gflo-vllm` (restarts with Docker), endpoint
`http://127.0.0.1:18000` (OpenAI API, `/v1/...`), key `~/.local/state/gflo-router/api-key` (0600; the path is the old
router's and every client reads it there; vLLM gets it from the env file `~/.local/state/gflo-vllm/env`, 0600). Names:
`qwen4-35b-nvfp4` (the skills lab's, `cell.sh`: this quantization's results stay apart from the old GGUF ones) and
`qwen4-35b` (the factory's; `ops/models/registry.json`). The llama.cpp router, the single-model `gflo-model` runner,
their GGUF models (about 550 GB), `ops/serve.py`, `ops/model.py`, the rig benchmark queue (`ops/rig_queue.sh`,
`queue_lib.sh`, its jobs) and the old `local-vllm` were removed on 2026-12-15 on the owner's word ("for now only qwen4");
git history has them, and the decision records below still describe them as they were.

```sh
ops/models/vllm_serve.sh up      # on the rig: (re)create gflo-vllm, wait until it answers (about 3 min), then `guard`
ops/models/vllm_serve.sh guard   # (re)start the image guard gflo-vllm-guard (below)
ops/models/vllm_serve.sh down
```

- Weights: `local-inference-lab/Qwen4-35B-A3B-NVFP4` commit 79ff2f5 in `~/llm-models/qwen4-35b-nvfp4` (fetch:
  `ops/models/fetch_qwen4.sh`, checksums beside it; ModelOpt mixed: NVFP4 routed experts, MXFP8 attention and lm_head; the n-gram
  embedding table, ~20 GB, stays in host RAM; its code files are byte-identical to Qwen's own repo). Image
  `vllm/vllm-openai` nightly of 2026-12-15, pinned by digest.
- Settings follow the vLLM recipe for Qwen4-35B-A3B with the values of the one documented single-RTX-5090 setup
  (discuss.vllm.ai/t/3281): prefix caching, NVFP4 KV cache with an FP8 indexer cache, fixed KV pool, BF16 SSM state,
  watermark 0.05, qwen4 tool and reasoning parsers, MTP with 3 draft tokens, context 524288 per request, at most 8
  sequences, 8192-token prefill chunks, memory share 0.93. Continuous batching merges all running requests into each
  GPU step. The context includes generation. Schedule full-window tests individually because the KV pool is shared.
  When requests compete, vLLM caps each long prompt at 2304 tokens per scheduling step (two aligned blocks).
  This leaves space for short prompts. A single request can still use the full 8192-token step.
  Workers with use_server_context report context_limit, prompt_tokens and reply_room during model_wait.
  A configured thinking budget uses at most three quarters of that room.
- Trial (2026-12-15, `ops/skilllab/parallel_bench.py`: 12k-token conversations, 600 generated; total / per stream
  tok/s for 1, 2, 3, 4 at once): llama.cpp (MTP 2) 173/217, 205/136, 221/107, 251/87; vLLM MTP 3 253/344, 383/261,
  536/222, 784/237; MTP off 106/116, 269/156, 406/155, 476/142; MTP 1 74/188, 149/135, 207/127, 263/103 (measured
  first, warm-up included). KV pool 549k tokens with MTP 3 (991k without), against llama.cpp's 262k; 3 and 4 prompts
  of ~100k at once all answered (18-24 s, no preemption, host RAM steady, container 18.6 GiB); a full request waits
  (`vllm:num_requests_waiting`, reason capacity) instead of failing, so the relay's room check is off
  (`RELAY_KV_BUDGET`, 0).
- Learned on the way: under WSL CUDA sees only 29.98 of 31.82 GiB free (0.95 failed at start); the Rust frontend
  (`VLLM_USE_RUST_FRONTEND`) ignores tool choice; the `qwen4` image tag cannot load this build's MXFP8 lm_head scales
  (the nightly can); Red Hat's NVFP4 build keeps a 41 GB BF16 n-gram table in host RAM, too much for WSL's 56 GB;
  pinned host memory is unavailable under WSL. One early run with MTP 1 failed all of 3 x 100k right after a
  `systemctl daemon-reload` on the rig; not reproduced, cause unknown: avoid daemon-reloads while vLLM serves. Models
  larger than the card would need llama.cpp's CPU expert offload (vLLM's `--cpu-offload-params experts` was about 3x
  slower in a public comparison).
- Image jobs and vLLM take turns: vLLM holds 93% of the VRAM, an image job (`ops/image`, a `media` lease) needs it.
  `gflo-vllm-guard` (`ops/gpu/vllm_guard.py`, a transient user unit from a copy in `~/.local/share/gflo-vllm`, started
  at boot by crontab) stops the container when a media lease holds the GPU (once vLLM runs no request, at most 10 min
  after the grant) and queues an `interactive` LLM lease of
  its own, so it is next once the image job releases; granted, it starts vLLM, waits until `/v1/models` answers and
  releases. Every model caller waits its GPU turn, so none meets a server that is starting. The image's lease hook
  (`ops/gpu/media_hook.py`) starts the image only once the server stopped answering (720 s at most, else the grant is
  given back). It starts only a container it stopped (marker `~/.local/state/gflo-vllm/guard-stopped`), so a
  deliberate `docker stop gflo-vllm` stays stopped. vLLM's sleep mode would be faster, but its endpoints need dev mode,
  whose admin routes the API key does not cover. Log: `journalctl --user -u gflo-vllm-guard`.
  Parallel trials: the lab relay (`ops/gpu/relay.py`) gives its GPU turn away only after every call it has in flight
  ended (first live switch, 2026-12-15: a safe point while another trial's call still generated handed the GPU over and
  that call was cut when vLLM stopped; the trial went on). Measured then: image request to vLLM stopped 20 s, image
  made in 55 s, vLLM answering again 2 min after.
- Metrics: vLLM's `/metrics` (`vllm:*`); the rig's collector (home-lab `ansible/files/rig/gflo-metrics.sh`) maps them
  onto the `gflo_llm_*` names of the Grafana dashboard "Factory" (tokens per second, cache, drafts, running and waiting
  requests, preemptions, KV use).
- Factory config: `"endpoint": "http://127.0.0.1:18000"`, `"model": "qwen4-35b"`, `"api_key_file"` the key above.
  Reasoning levels depend on the chat template (Qwen4 accepts `low`, `high`, `xhigh`, not `medium`): set
  `"reasoning"` for the worker and `"review_reasoning"` for the reviewer (default `medium`; the opt-in ensemble
  reviewer still sends `medium`).
- Factory requests under vLLM (2026-12-15): vLLM ignores llama.cpp's `thinking_budget_tokens` (1544 thinking tokens against a cap of 16) and reads `thinking_token_budget`, so the worker, mini worker, reviewer and ensemble send both; `reasoning_effort` reaches the Qwen4 template as before ("Reasoning effort is set to xhigh"). vLLM returns thinking as `reasoning` (llama.cpp: `reasoning_content`) and reads it back in the next request; the ensemble reviewer counts thinking from `usage.completion_tokens_details.reasoning_tokens` (vLLM's `/tokenize` takes `prompt`, not `content`). `gflo/documents.py` keeps its pinned request shape (`tests/test_reference_catalog_protocol.py`), so its 512-token cap does not apply under vLLM.

## Role benchmark (since 2026-12-08)

Since 2026-12-15 only its code is kept: the rig wrapper `ops/rig_rolebench.sh`, the queue and its jobs were removed with llama.cpp, and with one model it can compare only skills (the skills lab does that now). The rest of this section describes how it ran.

For independent local QA items, rolebench run supports `--qa-width 2`, `4` or `8`. Start with 4 for short inputs.
Use a new output directory per width. The default is serial. Workers checkpoint between complete batches.
Keep large prompts serial and compare accuracy separately from elapsed time.
Optional local settings for throughput experiments (use a fresh result directory)

- Set `qa_source_first` to true in the role benchmark base config to serialize the same authorized files in path
  order ahead of the objective and patch. The system instructions remain first. This changes prompt order, so
  keep the original layout for frozen comparisons.
- With `--qa-width 4` or another parallel width, set `qa_token_budget` to a positive integer in the base config.
  It limits the sum of server token counts plus 4352 tokens per review for reply and template overhead.
  Width is a ceiling. Items larger than the batch budget run alone under the server's own limit.
  This is a per-batch estimate, not a reservation across services. Each result includes the actual batch size.
- In a local atom run with `specialists`, `public_docs` and applicable references, `parallel_specialists: true`
  overlaps documentation research with independent test design when both roles use the same local model.
  The controller saves results and waits for both roles before planning. An already completed role is skipped.
  A higher-priority lease request may have to wait for the pair to drain.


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
- GPU-value rule (user question 2026-12-10, "are we just mad scientists?"): the rig measures only what public leaderboards cannot: whether a model runs correctly and fast here, how it does on the owner's tasks, and whether the factory delivers real requests end to end. Public leaderboards pick the candidates. Jobs 130, 150 and 200 are parked in `~/rolebench/queue/parked/` (never re-queued without the owner); an idle GPU is acceptable.
- GPU lease (unit 28, architecture decision 018; `ops/gpu/lease.py`, `gpu-lease`): every GPU user holds a lease. Classes, strictest first: `interactive`, `factory`, `batch`. Benchmarks call `gpu-lease checkpoint` between items and give way when a stricter request waits; a request from the holder's own process tree (`GPU_LEASE_ID`) is nested and granted at once. Remote holders (`acquire --ttl`) must `renew`. State in `~/.local/state/gpu-lease/state.json`; `gpu-lease status` shows holder and line. Installed on the rig by `ops/gpu/install.sh` (`~/.local/bin/gpu-lease`). The rig queue runs each job under a batch lease; rolebench checkpoints before every item (coder items now run one commit per drive) and `queue_lib.sh` `wait_yield` between models; safe points before every model call (`gflo/gpu_turn.py`, unit 28c: the GPU changes hands between model calls, so a stricter request waits seconds to about two minutes; equal classes take turns after `GPU_LEASE_SLICE`, default 1200 s; pauses are logged in `pauses.jsonl` and left out of `elapsed_s`, rows get `paused_s`, time budgets are extended by them; Harbor jobs still only between tasks); CPU-only work (a model's shell commands, acceptance and base test runs) marks the lease idle first (`gpu_turn.step_aside()`, `gpu-lease checkpoint --no-wait`, unit 28f), so a stricter request arriving while the tests run takes the GPU at once instead of waiting for the next model call; the job keeps working and waits at its next safe point; the issue loop answers under a `factory` lease (it says "queued" once and waits up to 50 min, `GFLO_LEASE_WAIT_S`, for the handover instead of skipping; a features task can hold the GPU about 40 min). Without gpu-lease on the rig everything falls back to the old yield file. Since 2026-12-14 (unit 31) an `llm` holder idle for `GPU_LEASE_LEND_AFTER` s (default 5, 0 = never) lends the GPU to the first waiting `llm` job and gets it back within one of the borrower's model calls after its own next safe point; agents in containers (Pi through Harbor) reach the router only through `ops/gpu/relay.py`, which takes those safe points per call (decision 018, update 2026-12-14). Skills lab cells: `ops/skilllab/cell.sh` (state and suites under `~/skills-lab` on the rig).
- Skills lab (unit 31): `ops/skilllab/runner.sh` on the rig works through experiments in `~/skills-lab/experiments/` one action at a time (`labplan.py next`): cells on the search tasks for every arm and `none`; an arm that scored higher but was opened in under half its runs is rerun as `ARM+forced`; arms whose search verdict is `helps` rerun on held-out tasks; the hosted judge (`judge.py`, Codex in its container with a staged access-only login) grades the held-out runs against each task's rubric; `promote.py` then publishes a skill to Forgejo `gradrix/skills` (mirrored to GitHub) only when search and held-out both say `helps`, the model opened it in at least half the runs, the judge's interval does not sit below zero and the privacy check finds nothing (private terms in `~/skills-lab/state/private-terms.txt`). Scoring check (2026-12-15): the reference solution (`harbor run -a oracle`, k=3) scored the same in all 3 runs on every search24 task, so the checks are deterministic. Two tasks were broken: buddy-sings (its checker runs `tests/probe_designer.py` directly, but the published suite lost every script's executable bit, 8613 files; `suite_net.sh` now gives each `#!` file its bit back, on a copy) and holoscan-install-debian (the reference solution itself fails: host borealis has no `/etc/apt/sources.list.d`; taken out of `lists/search24-search.txt`, 23 tasks, the old list kept as `.with-holoscan`). The baseline restarted on the fixed suite; its first 2 tasks are in `runs/_superseded-16k/search24-search-none-noexec`. Results: `runs/_calib-search24` (k=3, old suite), `runs/_calib-search24-x` (k=1, fixed suite). Pi gets the model's real limits (`cell.sh`, 2026-12-15): its context window and the cap of one reply are both the router's context for the model (262144 tokens, one llama.cpp slot, no server reply cap; `SKILLS_CONTEXT`), and Pi is pinned (`SKILLS_PI_VERSION`, 1.10.0; Harbor installs `@latest` per trial otherwise). Before, Pi's default 16384-token reply cap ended 1 run in 6 mid-thought with nothing written (scored near 0 for a harness limit) and its window was 131072; the search24 cells measured that way were archived to `runs/_superseded-16k/` and run again. Each row records `ended_on_cut` (the last reply stopped at the output limit); the checkpoint warns when over 10% of a cell's runs do. Pi compacts by default when under 16384 tokens of the window are free (1 run of 288 ever did). Trials run on `~/skills-lab/suites/skill2env-lite-net` (`suite_net.sh`: the same tasks, every phase on the public network; the rig's WSL kernel lacks `CONFIG_NFT_FIB_INET`, so Harbor's egress sidecar, which no-network and allowlist need, cannot start, and the owner wants plain trials with the internet anyway; every arm gets the same network). Cells run task by task under their own lease: factory class from 00:00 to 08:00 Europe/Vilnius (`SKILLS_NIGHT`, owner's choice 2026-12-14), batch otherwise; an interrupted cell resumes at its first unfinished task. Experiments run by `priority` (highest first); one that waits for another's cells lets the next run. Explore a skill's text: `python3 ~/skills-lab/code/ops/skilllab/skillexplore.py new NAME --skill ARM --base EXPERIMENT [--n 12] [--k 3] [--generations 3] [--proposals 3]`: it reuses the base experiment's `none` and skill runs, screens one variant per removed item and then per removed sentence on the 12 most informative search tasks, prunes what the skill is better without (gain beyond the skill's own noise and p ≥ 0.8), then lets qwen4 rewrite the text from its failed runs (`propose`, under a GPU lease), and sends the best text to a confirmation experiment NAME-confirm; the view shows what each part of the text does. Start an experiment: `python3 ~/skills-lab/code/ops/skilllab/labplan.py new NAME --arms a,b --n 24 --k 3`. Stop: `touch ~/skills-lab/STOP`. Stop one runner's cell now (to restart it on new code): kill the runner's whole process group, `kill -TERM -- -$(ps -o pgid= -p $(cat ~/skills-lab/runner.pid))` (or `runner-build.pid`); the steward starts it again. Killing `cell.sh` and its direct children leaves Harbor's own processes running: they finish their trial and write it into the cell's `jobs/` even after the cell was moved away, recreating the folder (2026-12-15: two such cut-off runs, score 0 with no model answer, landed in the new baseline and in an archived arm's place; moved to `runs/_superseded-16k/stray`). The steward on acer (`ops/skilllab/steward.sh`, user timer `gflo-skills`, every 15 min) restarts the runners, stages the judge login when `state/needs-auth` appears and pings the phone once per published skill. View: `https://skills.ts.vpn.lmgx.site` (`view.py`, installer `view_install.sh`, rig port 18220): experiments, verdicts, explorations; a running cell shows the rows of its finished tasks (marked partial) and its expected end. Throughput (2026-12-15): Pi is prepared once (`pi_cache.sh` builds `~/skills-lab/agent-cache/pi-<version>` with Harbor's own install snippet in a throwaway Debian container) and mounted read-only at `/opt/skilllab-pi` in every trial; `pi_agent.CachedPi` (`harbor run -a ops.skilllab.pi_agent:CachedPi`, PYTHONPATH at the code root) links it as `~/.nvm` instead of downloading nvm, Node and Pi (about 25 s of each 1-5 minute run), and falls back to Harbor's install when the copy is missing or another version; each trial still starts in a fresh container with a fresh session. Since 2026-12-15 the samples come from vLLM's `vllm:num_requests_running` and `num_requests_waiting` (llama.cpp's names still parse) and a never-idle GPU steps down only at 6 generating (`SKILLS_BUSY_DOWN`; vLLM still gained 46% from 3 to 4 streams). A task's runs go in parallel (`harbor run -n`), as many as `concurrency.py` decides from the model server's load during the cell's previous task, sampled every 2 s from `/metrics?model=M&autoload=false` (`load.jsonl`): idle in over 25% of samples, one more; requests waiting for a slot in over 10%, or never idle with 2.5+ generating, one fewer; between 1 and min(k, `SKILLS_MAX_PARALLEL`, default 3), starting at 2; state and history in the cell's `concurrency.json`, each task's count in `harbor.log`. One trial alone kept the GPU generating 57% of an hour (the rest is tool runs, setup and checks). Parallel trials share the cell's relay: it marks the GPU lease idle only when its last call in flight ends, rows take the union of the calls' GPU waits (not their sum) and count model calls from the trial's own trajectory. The checkpoint reports a cell whose model calls fail at the server (over 2% not 200 in 6 h). Room in the KV pool: when the calls in flight need more than the 262144-token pool, llama.cpp does not pause any of them, it fails all of them ("Context size has been exceeded"; measured 2026-12-15: three ~71k prompts at once ran, three ~100k prompts all failed). So the relay admits a call only when the calls in flight leave room for it (estimated from the request size, 3 bytes per token, plus 16384 tokens for the reply; `RELAY_KV_BUDGET`); the next call waits, its stream kept open with keep-alives like a GPU wait, and goes as soon as one ends. A call alone always goes, so one trial can still use the whole context. The wait is logged as `kv_wait_s` and counted with the GPU wait. Live trials (`/live`, `transcript.py`, 2026-12-15): the trials whose Pi log changed in the last 10 min and the latest finished ones; `/trial/<cell>/<trial>` shows one conversation newest first (task prompt, thinking, replies, tool calls and output, a reply cut at the output limit marked), read from the trial's `agent/pi.txt` while it runs and refreshed every 15 s; the lab's relay and router keys and long Bearer tokens show as `[key]`, outputs over 6000 characters are cut in the middle. Progress and tokens per cell are also on Grafana's Factory dashboard (home-lab `gflo-metrics`). Build tasks (2026-12-14): `ops/skilllab/tasks/build/` holds our own build-to-spec tasks for Pi + qwen4 (games `tetris`, `invaders`, `snake`; a browser app `budget`; a Python CLI `invoice`), each with a written spec, hidden checks grouped by behaviour (rules through the module's exported functions, then the page driven in headless Chromium; reward = share of checks passed per group) and a reference solution; `tasks/build/check.sh TASK reference|empty` proves in Docker that the reference scores 1 on every group and the empty starter about 0 (run it after changing a task). The shared image (`_shared/Dockerfile`, Playwright 1.49 with Node 22 and Python 3) lets the agent run and look at what it builds. Assemble a frozen suite on the rig with `tasks/build/make_suite.sh ~/skills-lab/suites/build-lite-vN` (a changed task means a new version) and start an experiment in the build lane: `labplan.py new NAME --arms a,b --suite ~/skills-lab/suites/build-lite-vN --all-tasks --lane build`; `--all-tasks` puts every task in both splits, so held-out is a fresh replication on the same tasks (it guards against chance, not against a skill fitted to these tasks). The build lane has its own runner (`SKILLS_LANE=build`, pid `runner-build.pid`, relay port 18101) beside the main one, both kept alive by the steward; their cells take GPU leases task by task and interleave. What each run built is playable at `https://play.ts.vpn.lmgx.site` (`play.py`, started by `view.py serve` on port 18221; its own origin because it serves model-written pages; GET only, files only from a trial's `artifacts/workspace/app`). Skills written for these tasks: `ops/skilllab/skills/build-verify` (generic: requirements checklist, run it as it will be used, one check per requirement) and `browser-game` (domain). Per-skill pages `/skill/<arm>` (`skillpage.py`): the skill's text, size, own files and the skills it hands work to, then every experiment it ran in with all arms side by side against no skill (mean score, no skill on the same tasks, paired difference and 90% interval, verdict, opened share, cost differences), task by task, and its runs with the checks below 1 linked to the built app; the home page lists every arm. Upstream watching (`upstream.py`, sources in `upstream.json`: simonasrazm/skills, simonasrazm/sflo-open, mattpocock/skills, our gradrix/skills): the build-lane runner reads each source's HEAD at most every 6 h; a changed watched skill set is snapshotted to `~/skills-lab/variants/<arm>~<commit7>/` and queued as experiment `up-<arm>-<commit7>` in the build lane (priority 1), which runs only the new version and reuses the no-skill cell and the previous version's cell (our pinned copy at first sight, then the previous upstream version); state and found changes `~/skills-lab/upstream/state.json`, shown under Upstream on the home page; force a check with `upstream.py check --force`. A watched skill's page has a Versions section: the source, the commit of this text (our pin from its SOURCE.md, or the upstream commit), the newest upstream commit and when it was read, a newer version with its regression run's stage, the text diff to it and a GitHub compare link, and every version found; the home page lists the watched sets with their state. A run whose agent never got a model answer (0 input tokens) has no score and its task runs again (`cell.sh`; until 2026-12-14 a task change could start the next task's relay while the previous one was still stopping, which voided 13 of 110 runs); a cell counts as finished only when every listed task is done. The third void attempt of one task writes `~/skills-lab/state/health-alert` (cell exit 76): the runner retries hourly instead of every 5 min, the view shows a red banner, the steward pings the phone once per alert, and the next task that gets model answers clears it. Every 15 min the steward also runs `checkpoint.py` on the rig (2026-12-15) and pings "Skills lab: N problem(s)" once per new problem, again every 12 h while any lasts, and "all clear" when they are gone: a cell active in the last day with over a quarter of its runs (or 3+) unscored for a reason other than the GPU queue; a cell a running `cell.sh` works on whose log has not moved for 4 h; no task finished anywhere for 8 h while cells run; failure lines in `runner.log` within 2 h; under 60 GB free; a screen chain that stopped without queuing its experiment. State: `~/.local/state/gflo-skills/checkpoint-*` on acer. The relay (`ops/gpu/relay.py`) answers a streamed call that waits more than 10 s for the GPU with its headers at once and an SSE comment line every 15 s until the turn comes: Pi's OpenAI client (openai 6.26) gives up on a request after 5 minutes without headers and clears that timer once headers arrive, and its stream parser skips comment lines, so before this a wait behind factory or photo work ended runs with no answer or half their work (2026-12-14: a one-hour wait voided a whole task). The relay also steps aside when it starts, so while Harbor pulls the task image, builds the container and installs Pi (minutes for SWE images) a stricter request takes the GPU at once. An upstream error after that point arrives as an SSE error event (the client retries); such a wait is logged when it starts (`wait_open`), so a run cut off while waiting still counts its wait. After each finished task, when the rig has under `SKILLS_KEEP_FREE_GB` (default 200) GB free, `cell.sh` removes that task's base image (the `FROM` of its Dockerfile; Harbor removes only the image it built), and then runs `docker builder prune -f`: Harbor builds the task image with BuildKit, which keeps its own copy of the base layers, so `rmi` alone freed nothing (2026-12-14: ~2.5 GB kept per SWE task, 89 GB in one day, 40 GB left; the prune gave back 92 GB and keeps the cache images still use). So public suites with a large image per task (SWE-rebench) cannot fill the disk; our build tasks' shared Playwright image is kept. Public suites as the main benchmark (2026-12-14): the build tasks were mostly at the ceiling for qwen4 (11 of the first 12 no-skill runs scored 1.0), so `swe-screen` runs no skill twice on 40 SWE-rebench tasks (fresh GitHub fixes, at most 2 per project; list `~/skills-lab/lists/swe-screen-search.txt`) to keep the tasks qwen4 sometimes fails; build2 and the experiments built on it are paused until the build tasks are harder. The screen chains on by itself (`screen` in its experiment JSON, `labplan.screen_step`, 2026-12-15): when a batch ends, the tasks with a valid run under 1.0 from every batch so far are the headroom tasks (a task the model always solves cannot show a gain); with fewer than search + held-out wanted (24 + 16) it queues the next batch of the pool (`~/skills-lab/lists/swe-pool.txt`, salted-hash order, at most 2 tasks per project) as `NAME-2`, `NAME-3`, ... up to `max` (200) screened tasks; then it splits them by a salted hash into search and held-out, queues the skill experiment `then` (arms, k, priority) on them and each from-scratch writer in `then.scratch` (`skillexplore` with that experiment as base). Fewer than `min` (16) headroom tasks after the pool or the cap is used up stops with a note in `screen_result`. A run that timed out after waiting at least a minute and a tenth of its time for the GPU (stricter work such as factory runs or photos went first; Harbor's time limit is wall-clock, 2026-12-14: one run waited 886 s of its 1800 s) is no measurement either (`lab.GPU_WAIT_TIMEOUT`): its task runs again up to 3 times without a health alert, after that such runs stay out of the comparison; every row also carries `gpu_wait_s`, and `agent_s` leaves the wait out. The home page's Run health table counts per cell the scored runs, runs without a model answer, timeouts, runs without a reward, other errors and runs that timed out in the GPU queue ("GPU queue"), the void attempts thrown away (red when over 10% of runs are unscored). Benchmark quality (2026-12-14): every build task is calibrated before use with `tasks/build/calibrate.sh [N] [TASK...]` (Docker, no model): the reference must score 1 on every group N times in a row (default 5; catches flaky checks), the empty starter low, and each variant under `TASK/calib/` (a partial solution with one feature broken, and a cheat that looks right with no real logic) inside the bands of its `expect.json` (mean and per-group ranges): a partial must lose exactly its group and a cheat must score low, so a score means what the groups say; `check.sh TASK reference|empty|VARIANT [N]` checks one; `new_task.sh` writes a new task's boilerplate. A task declares its split in `task.toml` (`split = "search"` or `"heldout"`); `labplan.py new --suite` uses declared splits when the suite has them, so held-out tasks are never seen while a skill is chosen or worded (build tasks: 12 search, 8 held-out). Every comparison also reports its resolution (`lab.resolution`): the smallest true score gain the experiment detects 4 times in 5 (from the spread of the per-task paired differences and the number of tasks, never below the noise floor) and the tasks a 0.1 gain would need; the view shows it as "Can see", the skill page under each verdict, so "no evidence" on a small experiment reads as "too small to tell". `skillexplore.py new NAME --skill ARM --base EXPERIMENT` now follows the base experiment's suite, lane and model, so our own skills can be improved on the build tasks; its confirmation runs on the base's declared held-out tasks. `skillexplore.py new NAME --scratch SKILL_NAME --base EXPERIMENT [--words 400]` writes a skill from nothing: it needs only the base's `none` runs, qwen4 reads their failed checks (the exact FAIL lines of our build checks) and writes general skills (a description that decides when the agent opens it, and a numbered body), each is screened against `none`, later generations rewrite the winner, and the best goes through the same confirmation on held-out tasks, judge, privacy check and promotion. `labplan.py new ... --model NAME` runs an experiment's cells on another router model (`ops/models/registry.json`; default qwen4-35b); the view keeps each model's experiments apart. The router holds one model at a time, so another model in a lane beside qwen4 work swaps models at every lease change: run model comparisons when the factory is quiet. Each experiment also shows its headroom: on how many tasks no skill scores under 0.95 (tasks the model already solves cannot show a gain; the first build runs, 2026-12-14, had no skill at 1.0 on budget and invaders, so the 15 later tasks have stricter specs and edge cases). Studio skill pages link to their agent benchmark results. Studio also lists the benchmarked skill sets (`studio.benchmarked`: the pinned upstream stacks `sflo`, `sflo-new`, `sflo-open`, `matt` and every newer upstream version under `~/skills-lab/variants/`) with source commit, newest upstream commit, size and their verdicts, linking to `/skill/<arm>`. A Studio job cut by a view restart (every deploy restarts the view) is queued again, at most twice, instead of failing. Comparison arms of the full stacks: `sflo` (pinned 4f2c724), `sflo-new` (upstream 0aee06d, `ops/skills/sflo-0aee06d`), `sflo-open` (github.com/simonasrazm/sflo-open, the SFLO port for open-weight models, `ops/skills/sflo-open`). Studio (`/studio`, Codex 2026-12-14, `studio.py`, `studio_http.py`, `trials.py`, `discovery.py`, `replay.py`): a skill library with versions, single-prompt trials with required and forbidden phrases against no skill, frozen case suites, per-model releases under `~/skills-lab/studio/published/`, and nightly drafts from recurring weak dimensions of the no-skill runs; its trials are single-turn text checks, so they show whether a text changes an answer, not whether a skill helps an agent do work (that is what the cells measure).
  Since 2026-12-12 (owner review of the scheduler): lease times count from boot (`CLOCK_BOOTTIME`, the state carries
  `clock` and `boot`; WSL2's wall clock jumps after the host sleeps, which moved ttl expiries and time slices); a reboot
  starts with an empty state, and wall-clock times an older copy wrote are converted (running jobs go on). A job whose lease is reaped (its `gpu-lease run` died) asks
  again with `gpu-lease rejoin` under the same name and class (`run` exports `GPU_LEASE_NAME`, `GPU_LEASE_CLASS`,
  `GPU_LEASE_KIND`) instead of using the GPU unleased. `pauses.jsonl` is trimmed past 2 MB to the last 3 days and the
  pauses of leases that still hold or wait. Installing: `ops/gpu/install.sh` refuses while a ttl lease (the image service) is held or awaited;
  then rebuild the image service at once (`ops/image/install.sh build` and `up`): its container carries its own copy of
  `lease.py`, and an older copy reads boot times as expired. Since this change the image service holds its leases by its
  own process (`gpu-lease acquire --hold-pid`, no renewals), which every version checks the same way.
- Benchmark steward (acer, user timer `gflo-steward`, every 2 h; units in `ops/controller/systemd/`): `ops/controller/steward.sh` probes the rig queue and starts a headless Claude Code session (`ops/controller/steward-prompt.md`) only when a job failed, the queue died, less than 6 h of GPU work is queued, or a day passed without a session. The session records results in the unit 25 plan, applies its rules, queues the next jobs, and ends with a status line sent to the phone (ntfy `homelab-alerts`, publisher token `~/.config/gflo/ntfy-token` from the home-lab vault): `ok` at low priority, `attention` at high. Changes of direction (new stages, suites, model families, more than 24 h of GPU for one idea) are written as questions for the owner, not run. Two failed sessions pause it (`~/.config/gflo/steward-paused`, urgent page); remove the file to resume. State and session transcripts: `~/.local/state/gflo-steward/` (`summary.log`, `probe.log`, `sessions/`). `steward.sh --probe` shows the decision without running anything; `--force` runs a session. The probe script goes to `bash -s` on the rig (its login shell zsh aborts on an unmatched glob, so an empty queue once read as "rig unreachable", 2026-12-11); "rig unreachable" means ssh itself failed (exit 255), anything else is "rig probe failed". Tests: `tests/test_steward.py`.
- Measurement review checklist (every new gate, score, job or suite, and every reviewer brief for one; unit 25 dig-deeper): (1) what does the score reward, and could a model rank first for the wrong reason (one component, a tie order, a label imbalance)? (2) what happens on missing, unscored or malformed data: does it fail closed? (3) is every planned model or item actually in the run (lists from the registry and roster, sizes recorded)? (4) is there a test that shows the gate or alarm firing on bad input, checked by breaking it? (5) does the job's decision rule match the plan's acceptance, and is the difference it acts on larger than the noise (paired interval)? (6) can the run be disturbed while it runs (deploys, other GPU users), and would we notice?
- The GPU guard in `run_role` (restart once, stop with rc 90, INVALID_CPU with rc 91, stale INVALID_CPU cleared) is tested by `tests/test_queue_jobs.py` `GpuGuard`, each path checked by breaking it.
- Roster: `ops/models/roster.json` lists every candidate (all registered) and every exclusion with its reason; `tests/test_roster.py` checks both ways. Since 2026-12-15 the only candidate is qwen4; the llama.cpp models are excluded with that reason.
- Rig deploys while a benchmark runs: don't. All three GPU losses in the router (2026-12-09 and 12-10) followed a `systemctl daemon-reload` on the rig, two from our own deploys (unit 25 dig-deeper; proven 2026-12-14: the router keeps its loaded model, but the next model it loads runs on the CPU; home-lab plays now reload only on change and restart the router right after). Deploy rig units between queue jobs (`touch ~/rolebench/queue/yield` holds the queue before its next model), and alerts `gflo-router-cpu-fallback` and `gflo-queue-job-failed` page through ntfy.
- Rig disk (2026-12-15: 87% full, mostly `~/llm-models`, 565 GB, of which 138 GB image models). `ops/rig_cleanup.sh` runs daily at 04:17 from crontab (`ops/rig_cleanup.sh --install`; log `~/.local/state/gflo-cleanup/log`): factory deploy images beyond the live one and the newest 3 per service, untagged images, and the clones and sandboxes of factory runs older than 14 days (their records stay); never models, named volumes, `gflo-image` or anything a container uses; tests `tests/test_rig_cleanup.py`. The issue loop starts no build while the rig has under 30 GB free (`GFLO_MIN_FREE_GB`; log "waiting: the rig has N GB free"). Grafana alert "Disk almost full" (85%) covers the rig.
- Base config keys for arms: `"constrained": true` holds QA verdicts to a JSON schema through the server's grammar (`response_format` `json_schema`, `gflo/review.py` `review_schema`); `"sampling": "recommended"` with `"seed": N` sends the registry's publisher sampling (`sampling` per model: temperature, top_p, top_k, with its `source`) on every chat request; filters the publisher does not state are switched off (top_k 0, min_p 0) rather than left at llama.cpp's defaults. `standings.py` keeps skill arms apart (MODEL+ARM), skips cells marked INVALID_CPU and breaks ties by name. Without them requests keep their own values: greedy for QA and coder, the server default for researcher and orchestrator. Rolebench binds OUT to the registry entries, so use a new OUT per arm.
- Separate reviewer: base config key `"review_model": "<registry name>"` sends the factory's review requests to another model. `rolebench.py` runs it at its own registry reasoning level, not the coder's (until 2026-12-11 it used the coder's: job 145's screen half ran flash-next-coder at `high`, its features half at `medium`). A finding about a file the candidate should have changed but did not cannot cite that file (only changed files are shown on large projects), so the corrected retry tells the reviewer to cite line 1 of the closest shown file and name the missing one; both invalid answers are recorded as `review_invalid` events.
- Comparing two arms on the features gate: `ops/benchmark/gate_repeats.py --base OUT... --new OUT... --of 6` over several `gate.py run` directories per arm. Never compare arms on one run each: at temperature 0 the same coder on the same task still writes another patch each time. The new arm is adopted only if it delivers at least as much with fewer false accepts; missing or unscored tasks give `incomplete` and exit 1. `gate.py run` gives way to stricter GPU leases between tasks.
- External baseline (user, 2026-12-10: "is it worth it versus Luna?"): `ops/benchmark/codex_arm.sh [--source gflo|home-lab] [--model gpt-6-luna] [--effort medium] [--repeats 3] [--commits C1,C2]` on acer runs Codex CLI (the user's ChatGPT login, no API key) on one manifest group's tasks. Allowed sources (`external.py` `ALLOWED_SOURCES`): gflo, and the user's private repositories since 2026-12-10 (user: the code was written with OpenAI and Claude tools already; decision 006); the manifest labels the running-coach tasks `home-lab`. Secrets never: a snapshot with secret-looking files (`.env` other than `.env.example`, keys, vault files) is refused. Hidden tests never leave the rig. Codex and every command it runs live in a `python:3.12` container with the task's frozen dependencies; the login is copied into a private `CODEX_HOME` per run and copied back only if Codex refreshed it. Patches, token counts and times stay under `~/.local/state/gflo-external/` on acer; the script then scores them on the rig with `ops/benchmark/external.py` (the task's visible checks decide accepted/rejected, `score_tree` the hidden tests), rows in `~/rolebench/u25/external-<model>@<effort>/r<k>/` (efforts never mix as repeats). The snapshot's old `.scratch` notes are dropped and its git history rebuilt before Codex sees it; the container is on an internal network whose only exit is a Squid proxy passing TLS to OpenAI hosts only (`ops/benchmark/codex-egress.squid.conf`). Queue job 129 runs the screen's top coders on the same 5 tasks (subset `gflo-public`) and prints the comparison; any time: `standings.py coder ~/rolebench/u25/gflo-public ~/rolebench/u25/external-gpt-6-luna@medium/r* --items <gflo-public commits> [--metric hidden]`. Read both metrics: `delivered` needs the factory's accept, and an external patch has no reviewer (only the visible checks), which favours it; `hidden` scores the hidden tests alone, the like-for-like coding comparison. Other differences: Codex's own agent loop, one attempt instead of up to three. Training-data contamination is practically ruled out: the task commits are from 2026-10-02, far newer than any hosted model's training data.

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

### Issue loop: asking the factory (v1 2026-12-09; owner experience and lab view, unit 23a-b, 2026-12-11)

In `gradrix/home-lab` or `gradrix/control-plane`, click "New issue" and pick **Ask the factory**
(`.forgejo/ISSUE_TEMPLATE/ask.yaml` in each repository): one dropdown (a question, or something changed or built) and
one text box; it sets the `factory` label, and the loop adds `question` or `change` from the dropdown. Labels set by
hand (`factory` + `question`/`change`/`app`, `web`) still work. Every 2 minutes `ops/controller/issues.sh` (user timer
`gflo-issues` on acer) picks up issues whose thread waits for the factory.

- Which issues: every open issue labelled `factory` in each repository with the topic `gflo-factory`. The loop reads all open issues and checks the label itself (2026-12-14): Forgejo answers a label filter from its search index, which lagged 55 minutes on control-plane#22 and #23, and a filter naming a label the repository lacks seemed to match every issue (gflo had no labels, yet its unlabelled #3 was built). Each factory repository needs the labels `factory`, `change`, `question`, `app`, `project`, `working`, `stuck` and `web`.
- Questions: one "Got it" note (or one "Queued" note while a benchmark holds the GPU), then `ops/factory/answer.py` on
  the rig (the researcher role's loop from `ops/benchmark/research.py`) posts the reply as `factory`. Comment again for
  a follow-up. By default the researcher reads snapshots of the factory repositories' `main` (vault files emptied) and
  `lab-now`, a live read-only view of the lab written on acer just before the run by `ops/controller/infra_snapshot.sh`
  (services up or down, firing alerts, host CPU/memory/disk, certificates, the rig's GPU, lease, model and queue, open
  issues, pull requests and checks): a fixed set of Prometheus queries (`PROMETHEUS_URL`, default node-1:9090) and
  read-only Forgejo listings, so the model cannot choose a query and nothing in it is secret. With the label `web` it
  gets only web search and fetch through the research zone, never both (decision 005).
- Change and app requests (unit 23c, 2026-12-11): one "building" note carrying the run id, then
  `ops/factory/request.py` runs in the background on the rig under a factory GPU lease (`~/factory/changes/REPO-N/TIME/`,
  status in `status.json`, engine record in `engine/record.json`, log `request.log`): it clones `main` as `factory`
  (token from `~/.local/state/forgejo/factory-token`, passed to git through its environment), empties vault files in a
  local-only commit, runs the request engine (queue state in OUT/state, one per build, so builds can overlap) (`ops/factory/engine.py`: intent, plan, tested steps, final check), and on
  success replays the step commits onto the real `main` as branch `gflo/issue-N-TIME` and opens a pull request. The
  loop checks the run every round and says the outcome once: "Ready for review" with the pull request (ping "Ready to
  review"), the engine's one question for the owner (ping "Needs you"; the answer starts a new build), or stuck
  (a step failed, the final check rejected it, the run failed or vanished; ping "Needs you"; any reply retries).
  When the owner has a runtime grant for the repository (`~/.config/gflo/runtime/OWNER-REPO.json`, see "Runtime access"),
  the request carries what production will receive (`request.runtime_contract`, 2026-12-12): plain settings with values,
  secret names only, the JSON shape of read-only files (keys and types, no data) and the network; a resumed run keeps
  the request it started with. control-plane went live built against settings nobody had told it about and showed
  nothing.
  A repository with no project yet (no pyproject.toml or requirements*.txt) first gets a commit starting a Python
  project (manifest and one passing test), pushed with the change, so the change queue can prepare and test steps.
  Nothing is pushed unless the final check accepted the change; `main` takes it only when the owner merges. A comment
  written during a build does not reach it (the reply says so; comment again after it). An edited build note gets one
  stuck note instead of a build (run ids reach rig commands only as `[A-Za-z0-9._-]+/[0-9]+`).
  The loop runs from the deploy checkout `~/gflo-live` (since 2026-12-12, `ops/controller/install_live.sh`, units in
  `ops/controller/systemd/`): it fast-forwards to Forgejo `main` before each round, so a pushed commit goes live on the
  next round and a working tree's edits never do (an unfinished edit went live on 2026-12-11; another Claude session
  edits the same working tree). Pathguard runs from it too. Rolling back is pushing a revert.
  Every initial and repair round ends with an `end-to-end` step the engine appends: a test that starts the program as its README documents
  (a real process, no backing systems, the project's own code not mocked) and exercises each acceptance criterion a
  running program can show; failures are fixed in the code (control-plane#1: the final check read the code and
  accepted, and `/api/services` returned 500 when the app was started). Until a round of the run has accepted it, an `end-to-end-harness` step comes
  before it: the fixture that starts and stops the program, a health test and deploy.json, so the end-to-end step only adds
  the criteria (one step doing all of it ran out of turns, control-plane#1, 2026-12-13). The same pre-delivery check refuses a CI
  workflow that sets an env value to a loopback address for its steps (the service must listen on 0.0.0.0; control-plane PR 12
  passed in the factory and failed every end-to-end test in CI, 2026-12-13). Packages the factory declares must exist on
  PyPI with a first release at least 90 days old (`package_problems`); otherwise the planner chooses again.
- Merging on its own (product decision 007): in a repository with the topic `gflo-automerge`, a delivered build's
  pull request is merged by the issue loop (owner's token on acer, `force_merge`) once it was opened by the factory and
  its explicit `trusted/paths` and CI checks succeeded on that head, with current engine verification; the thread gets "Done: built,
  tested and merged" and the ping "Done". Failed checks: stuck note and a "Needs you" ping, nothing merged. New
  project repositories get the topic; home-lab does not until its deploy has canary and rollback.
  Missing checks never permit merge. `GFLO_CI_CHECKS` is a comma-separated set of exact CI contexts (default
  `CI / test (pull_request)`); `trusted/paths` is always required. The trusted controller may explicitly list
  CI-free repository full names in space-separated `GFLO_CI_FREE_REPOS`; only CI is omitted there. Legacy builds
  without a verification receipt wait for review/rebuild. Every final verdict covers all original IDs with evidence.
- Deploying services (product decision 007): after the factory merges a pull request, a repository with
  `deploy.json` at its top (`{"command": [...], "port": N, "health": "/path", "smoke": {"path": "/", "status": 200,
  "contains": "expected content"}, "env": {...}}`, no secrets; the engine's
  end-to-end step writes it for services and tests that exact command) is deployed on the rig by
  `ops/apps/serve.py deploy NAME --repo OWNER/REPO --out RUNDIR/deploy` (started by the issue loop, CPU only): fixed
  build recipe (python:3.12-slim, `pip install .`, user nobody; the repository's Dockerfile is ignored), staging on an
  internal network with production limits (readiness HTTP 200 and declared user-operation status/body, with
  `Host: NAME.ts.vpn.lmgx.site`), switch of container
  `gflo-svc-NAME` (read-only, no capabilities, 1 GB, 256 processes, published only on the rig's mesh address
  `100.64.0.5:PORT`, ports from 18100 in `~/gflo-apps/services.json`), health check through the mesh, automatic
  rollback to the previous image (or stop) on failed start, failed check or check exception. An unhealthy restore is
  `rollback_failed`, never a successful rollback. A live image without matching retained run settings cannot be
  replaced. Deploys serialize state/port allocation; successful metadata switches atomically. Log `~/gflo-apps/services.jsonl`; `serve.py status` lists the
  live services. The thread gets "Done: built, tested, merged and live at URL" (ping "Live") or a stuck note with the
  deploy log. Verified live 2026-12-11 with a throwaway service: deployed, reachable from acer over the mesh; a
  broken release was stopped at staging and the live one kept serving.
  Once live, the issue loop gives the service its https name with `ops/controller/route.sh add NAME PORT HEALTH SMOKE_JSON`
  (trusted, acer): one line in home-lab `ansible/group_vars/all/factory_services.yml` (own clone
  `~/.local/state/gflo/home-lab`, never the owner's working tree; joins `caddy_mesh_apps`), committed and pushed,
  `site.yml --tags headscale --limit node-1` applied (the role validates the Caddyfile first), then the new name and
  the core names (Forgejo, Grafana, Prometheus) must answer; otherwise the commit is reverted, applied again and the
  core names checked (exit 2 pages the owner: the lab did not answer after the revert). Both readiness and the declared
  user operation must work through the HTTPS name, including when a route already exists; a failed intended route
  is a failed release even if the mesh container answers. The operation check (15 s per request) logs why it refused (no complete answer in time, a wrong status, missing text), and the issue loop puts that reason into the deploy status the next attempt reads. `route.sh remove NAME` takes a
  service off. Verified live 2026-12-11: a throwaway service routed in 2 min 19 s (https 200 from acer), then removed.
- Changing the lab on its own (decision 007): in a repository with the topic `gflo-autoapply` (home-lab), a factory
  pull request whose checks passed goes through `ops/controller/labapply.sh` (trusted, acer, own clone): `check HEAD`
  names the playbooks it changes (a top-level playbook, or a role used by at most 3 playbooks besides `site.yml`;
  Markdown needs none; anything else, such as group_vars, host_vars, inventory, `site.yml`, services code or scripts,
  is refused and the pull request waits for the owner) and dry-runs each (`--check --diff`); then the issue loop merges
  it and `apply MERGE` applies them, reads the Prometheus targets that are down (`up == 0`, `probe_success == 0`) and
  the core names before and `GFLO_LABAPPLY_SETTLE_S` (180 s) after; a target that was up and is now down is harm: the
  merge is reverted on `main`, the playbooks applied again, health read again. Any revert, or more than
  `GFLO_LABAPPLY_DAILY` (4) applies a day, pauses all lab applies until the owner removes
  `~/.local/state/gflo/labapply-paused` on acer. One lab change at a time: labapply holds `gflo-route.lock` (shared
  with route.sh and the Hermes heals and releases); a caller that already holds it on fd 8 (Hermes `infrarelease`, from
  its pause check through dry run, merge and apply, since 2026-12-19) passes it down and labapply runs under it.
  Thread: "Done: … applied to the lab" (ping "Applied"), or a stuck note
  saying what went down and that it was reverted (ping "Needs you"). Verified live 2026-12-11: home-lab #4 (homepage
  comment) and #5 (a new homepage probe, five hosts) applied with health checks; #6, a deliberate break (homepage moved
  off the port Caddy uses), was detected by the homepage probe 3 minutes after the apply, reverted, re-applied and
  healthy again (6 min 50 s), and the breaker paused further applies.
- CI for factory repositories (2026-12-11): the untrusted runner VM on acer serves all of the owner's repositories
  (home-lab `runner_scope: gradrix`, labels `docker` and `untrusted`); before, control-plane and the factory's projects
  had no runner and their CI never ran. Checks still pending an hour after a pull request opened
  (`GFLO_CI_WAIT_S`) are reported as stuck instead of waited for. A reply to that note checks the same pull request
  again first (the cause is often outside the change: a runner, an image, a guard); a second checks failure of the same
  run makes the next reply build anew. Only the files the final check accepted merge on their own: the pull request's
  head must be that commit, or built on it without file changes (Forgejo compare: no files from accepted to head, no
  commits from head to accepted; Forgejo gives no real tree ids), as a commit that only re-runs CI is; the hour is counted from the
  head commit. `pathguard.sh` guards every `gflo-factory`
  repository of the owner (default: `.forgejo/`, `.github/`, `.githooks/`, secrets files) and lets a Forgejo workflow
  written by the factory pass when every job runs on `untrusted` and it references no secret, no job token and no
  `pull_request_target` (decision 007). A factory Python test module under `tests/` (`test_*.py`) is exempt from the secrets-name rule alone, so a test of secret redaction passes while secret files and every other guarded path still fail (control-plane#23 lost an attempt to it, 2026-12-14); tests `tests/test_pathguard.py`.
- A failed deploy is fixed by the factory once on its own (2026-12-11): the loop posts a `retry` note with the deploy
  error (no page) and starts a new build whose request carries that note; a second failed deploy since the owner last
  wrote goes to the owner (stuck, ping "Needs you"). `serve.py` refuses a deploy.json that listens on loopback
  (127.0.0.1, localhost, ::1 in an env value or command argument) before building, and the engine's end-to-end step
  tells the builder a service runs in its own container and must listen on 0.0.0.0 (control-plane#1: the factory set
  `CONTROL_PLANE_BIND=127.0.0.1`; staging caught it, nothing live changed). The engine runs the deploy's own deploy.json
  check (`engine.deploy_problem`, serve.py `manifest`) before its final check; a refusal is repaired like a final
  rejection (control-plane PR 8 sent `health` as an object). A rebuild's request carries the factory's stuck notes too.
- Fewer stops (owner 2026-12-11: "retry a few times with different tries, keeping what was tried and how it failed"):
  every failure of a change (build stopped, rejected or died, checks failed, deploy failed) starts another attempt on
  its own, up to `GFLO_AUTO_ATTEMPTS` (2) more per owner message: a quiet `retry` note in the thread carries the
  failure (no page; for failed checks, the failing lines of the CI log, read from Forgejo's log store on node-1 since
  its API serves no logs), a failed pull request is closed first; only when the budget is spent is the issue stuck, with
  one page saying how many attempts were made. Each new build gets the earlier runs of the same request
  (`request.py earlier_attempts`: plan, repair diagnoses, failed steps, unmet criteria, deploy error, failed checks
  with their CI log lines kept as `checks.txt` in the run, last 4 runs)
  as `earlier_attempts`: the planner must say in `different` what it does differently, a plan equal to an earlier
  one is refused (`engine.check_different`), and repairs see them too. A new build also keeps the work the latest earlier run had
  accepted (`request.py carry`, owner 2026-12-13: control-plane#1 rebuilt it 25 times): that run's step commits are
  replayed onto the fresh clone (any conflict: a clean start), listed in `carried.json`, given to the planner as
  `already_done` (plan only what remains), and the change is shown and delivered from before them (`change_base`). An owner message gives a fresh budget. A run
  whose process vanished without an outcome (the rig's WSL restarted under two builds at 21:42) carries on in the same
  directory, up to `GFLO_RESUMES` (2) times, without spending an attempt. A run that failed on the hosted model's usage limit ("hit your usage limit" in its Codex logs) is neither retried nor healed: it waits `GFLO_LIMIT_WAIT_S` (1800 s) and resumes in the same directory, up to `GFLO_LIMIT_RESUMES` (8) times, without spending an attempt (2026-12-14: the limit failed two builds in seconds).
- The last attempt on its own is planned by the hybrid master (decision 006, 2026-12-11): before it, the loop runs
  `ops/factory/master_plan.sh` on acer in its own transient unit (`systemd-run`): Codex CLI (`GFLO_MASTER_MODEL`,
  default `gpt-6.1-sol`, medium) reads a read-only checkout of the repository (vault files emptied, secret-looking
  files removed) with the request and the earlier attempts (`request.py earlier --out DIR`), through the
  OpenAI-only egress proxy of the Codex baseline, and answers with a plan; the build gets it as `request.py --plan`.
  The engine checks it like its own planner's (shape, packages, different from earlier attempts) and plans locally
  when it fails them (`record.json` `given_plan.refused`); a master that fails or gives no answer within
  `GFLO_MASTER_WAIT_MIN` (40) leaves the attempt to the local planner. Off with `GFLO_MASTER_ON=0`. First live plan
  (control-plane#1, 83 s): it found that the earlier attempts' tests enforced the wrong `health` type.
- A refused `deploy.json` gets a targeted fix round (2026-12-12, control-plane#1 failed on its manifest in 3
  attempts): when the deploy's own check refuses the manifest, the engine runs one step with the exact error and the
  schema, plus the end-to-end gate, at most `MAX_MANIFEST_FIXES` (2) times before the planner's repairs; these rounds
  (`record.json` repairs with `kind: manifest`, queues `manifest-N`) do not count against `MAX_REPAIRS`.
- Issues close on their own (owner 2026-12-12: "would issues accumulate and never close?"): a change that is live,
  applied or merged closes its issue once its "Done" comment is posted (a lost comment keeps it open, so it is said
  next round); an answered question closes after `GFLO_CLOSE_ANSWERED_DAYS` (3) days without a follow-up. Stuck
  issues and changes waiting for review stay open. The loop reads open issues only: reopen and reply to continue.
- Observability (unit 30): every round sends the rig `~/factory/loop/round.json` (time, exit code, failing line,
  interventions per issue) and appends its issue events to `~/factory/loop/events.jsonl` (the logged lines without
  "running"; kept on acer while the rig is unreachable). An intervention is an owner comment labelled as posted by
  Claude or Codex for the owner, or a hand action recorded with `issues.sh --intervention REPO N TEXT`; `issues.sh --stop REPO N TEXT` stops every
  process of the issue's builds on the rig and records it (killing only `request.py` left its change queue holding the
  GPU, 2026-12-13; the loop resumes a stopped build, close the issue to park it); counts persist in
  `~/.local/state/gflo-issues/interventions.json`. A delivery of an issue with any intervention counts as rescued.
- Self-healing (unit 30 slice C, decision 008): when a build fails because of the factory itself (`ops/factory/heal.py
  classify` on the rig: an exception in the controller or engine, a budget spent while nothing moved, a queue that never started, a crashed
  exploration; a deadline that found the worker still writing turns (one within 10 minutes of the end) was slowness and
  goes to the normal retry, a failing step, a rejected final check or an owner question are the request's), the loop sends main to
  the rig as a git bundle (the rig has no Forgejo access), stages a run-only Codex login and starts `heal.py run`: Codex
  (`ops/factory/codex_box.sh`, egress only to OpenAI) writes a failing test, then the fix, with synthetic data (the repo
  is public). The patch is offered only when its tests fail on main and pass with it, the whole suite passes, and a fresh
  read-only review approves, weakens no safeguard, copies nothing from the evidence and finds the mechanism it fixes shown
  in the evidence (not only plausible: 2026-12-13 a verified fix for a "trickling response" the run never showed was
  blocked by hand). On acer the loop checks the paths
  again (a test module, code outside tests, nothing under ops/lab, .githooks, docs/decisions, pathguard, hosted_auth or
  the healer itself), commits "Self-heal: KIND in FILE" to Forgejo main and GitHub, notes `healed` on the issue (one
  default ping) and builds it again; `~/gflo-live` picks the fix up next round. The same failure after a fix reverts it;
  two reverted fixes in a row write `~/.local/state/gflo-heal/paused` and page the owner (remove it to resume). At most
  `GFLO_HEAL_PER_DAY` (3) fixes a day; `GFLO_HEAL_ON=0` turns it off. Ledger: `~/.local/state/gflo-heal/heals.jsonl`.
  When Codex finds nothing to change on main and the build ran on older factory code (`RUNDIR/code.sha`, written at
  start), main has most likely fixed it already: the issue is built again on main with a `healed` note, and that build
  does not count as an attempt (2026-12-12: gflo#1 spent its last attempt on a bug fixed an hour before).
- Live exploration (unit 30 slice B, decision 008): a change that goes live is not called done until
  `ops/factory/explore.py` has used it (Playwright on the rig under a factory GPU lease, GET only, same-origin pages,
  model-free checks for load errors and "not set up" text, the role model judging each acceptance criterion). Only something the pages show wrong or missing is `partial` or `not_met`; what pages cannot tell is `unverifiable` and is not a gap, an empty list from an empty source is right, and text the app displays from its data is data (2026-12-14: control-plane#23's judge read an issue title as a warning). The release
  is remembered in RUN/released so later rounds do not merge, deploy or route again. Gaps: an `explore` note with the
  findings, and a new build on its own whose request carries them ("Found when the factory used the live app"), at most
  `GFLO_EXPLORE_ROUNDS` (2) times since the owner last wrote; then stuck with a ping. OK: "Done" says what was checked; a
  failed exploration says so and still closes.
- Proposals (unit 30 slice D, decision 008): an exploration that finds the request met also asks the role model for at
  most 3 next improvements grounded in the pages (explore.py `proposals`, risk low/medium/high; anything that writes,
  sends, deletes, restarts, deploys or touches auth, data or the network is never low, whatever the model says). The
  loop files each as an issue in the app's repository (labels `factory`, `change`). One low-risk proposal a day per
  repository is built on its own through every usual gate; the rest carry `factory-proposed` and wait (remove the label
  to build, close to drop; at most `GFLO_PROPOSALS_OPEN_MAX` (5) open). A title is proposed once; ledger
  `~/.local/state/gflo-issues/proposals.jsonl`; `GFLO_PROPOSE_ON=0` turns it off. Proposals page nobody.
- Branches: a merged pull request deletes its branch; hourly, a `gflo/issue-*` branch with no open pull request (its
  attempt was replaced, or it never got one) is deleted once its last commit is a day old (`GFLO_SWEEP_EVERY_S`, 0 off).
- Repairs may search the web (2026-12-11): when the research zone is up on the rig (network `gflo-research`), a
  repair may answer `{"action": "search", "query": ...}` up to `MAX_SEARCHES` (2) times before it decides; it gets
  the results and the top page's text (`request.py zone_search`, the zone's `gflo-webtool` behind its egress proxy).
  Queries go to public search engines: the prompt allows only public software, and the engine refuses a query naming
  the lab domain, the owner or a private/VPN address (`engine.PRIVATE`). The record keeps each repair's queries.
- New projects (owner 2026-12-11): the template's third choice "A new app or project (its own repository)" (or the
  label `project`) on any factory repository. On the trusted controller, with the owner's token (never sent to the
  rig), the loop creates a private repository under the owner, named after the issue title or a "### Repository name"
  section: description marker `[gflo:REPO#N]` (a retry reuses that repository; a taken name without the marker is
  never touched, `NAME-2` ... `NAME-9` are tried), topic `gflo-factory`, the factory as write collaborator, the
  factory labels and issue template, a CI workflow on the untrusted runner (`ops/controller/project-ci.yml`: pytest; the
  merge waits for its "CI / test (pull_request)" check, which gflo#4's first pull request waited for in vain, 2026-12-14;
  checked every round, so older project repositories get it too), `main` protected (only the owner pushes or merges, one approval). Then the
  change build runs there (`request.py --repo NEW --thread REPO#N`); the pull request links back to the issue and the
  outcome is posted in the original thread. A new repository starts as a Python project (other stacks: not yet).
- Self-improvement (owner 2026-12-11: "factory has to be autonomous"): every finished build appends one line to the
  rig's ledger `~/factory/ledger.jsonl` (outcome, failed steps with their acceptance messages, repair diagnoses, unmet
  criteria, error; `request.py remember`). Only when switched on (`GFLO_IMPROVE_EVERY_S` set to an interval in seconds; off by default since 2026-12-14), at most once per interval (stamp
  `~/.local/state/gflo-issues/improve.stamp`) the issue loop starts `ops/factory/improve.py run` on the rig under a
  batch GPU lease (`~/factory/improve/TIME/`): the planner looks for one problem in the factory itself that recurs in at
  least two troubled runs and files it as an "Ask the factory" change request on `gradrix/gflo` (Forgejo, private copy
  of the public GitHub repository, topic `gflo-factory`, label `self-improvement`). The loop builds it into a pull request
  like any other change; merging stays with the owner. Bounds: at most 2 proposals open, a problem (`key`) is proposed
  once (`~/factory/proposals.jsonl`), `--dry-run` files nothing. `git push` from this checkout goes to GitHub and Forgejo;
  after merging a factory pull request on Forgejo, pull it here before the next push.
- Phone (ntfy, topic `GFLO_NTFY_TOPIC`, default `homelab-alerts`, token `~/.config/gflo/ntfy-token`): "Answered: TITLE"
  at default priority, "Needs you: TITLE" at high priority when a run failed; each opens the issue. No progress pings.
- Robustness: threads are read page by page (Forgejo returns at most 50 comments a page); a comment or label that
  cannot be posted is logged and skipped, never stopping the round for other issues; no "Answered" ping for a lost reply.
- Failures: a plain "I couldn't finish this one. Reply here and I'll try again" with the technical tail folded under
  "Technical details", label `stuck`.

Labels: `working` while it runs. Model: `GFLO_FACTORY_MODEL` (default qwen4-35b until the role comparison picks one), or
`roles.researcher` in the factory config (`ops/factory/modes.py`, unit 26a), at its registry reasoning level
(as in the benchmark; the base level "medium" is refused by qwen4-35b's template).
Runs: `~/factory/runs/` on the rig. Manual test: `GFLO_IGNORE_BUSY=1 ops/controller/issues.sh`; the lab view alone:
`ops/controller/infra_snapshot.sh DIR`. Tests: `tests/test_issue_loop.py` (fake Forgejo, ntfy, Prometheus and rig;
needs jq, so it skips in `make check`'s image and runs on the rig or in a container with jq).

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

## Image service: photos into Immich (unit 28d, [decision 019](decisions/architecture/019-image-service.md))

`https://image.ts.vpn.lmgx.site` (mesh only): a page with three modes. *Text to image*: model, quality, size, seed, and under "Advanced" steps,
CFG, negative prompt and how many images. *Edit an image*: a source (a file, or the Edit button on a result) plus an instruction. *Upscale only*.
"Upscale the result" (any mode) runs an upscale engine after the image is made, to a 2560, 3840, 5120 or 7680 px long edge: Real-ESRGAN x4plus (default, two passes
when the target is more than 4x the source) or SeedVR2 (below, up to 5120 px). Models (`ops/image/presets.json`, one at a time on the GPU):

| id | model | does | licence | measured on the 5090 (warm) |
|---|---|---|---|---|
| `qwen-omni` (default) | Qwen-Image-2.1 Uncensored Omni, GGUF Q8_0 | generate, edit | Qwen research | fast 4 steps about 60 s with the model load, quality 35 steps about 2 min |
| `z-image-turbo` | Z-Image-Turbo 6B | generate | Apache-2.0 | 1536x1024 in 47 s with the load (31 s of it) |
| `z-image` | Z-Image 6B base (negative prompt, 30 steps CFG 4) | generate | Apache-2.0 | 768x1152 quality in 37 s with the load |
| `flux2-klein-4b` | FLUX.2 klein 4B distilled | generate, edit | Apache-2.0 | 4 steps in 15 s with the load, edit 38 s |
| `zit-nsfw-v2` | Z-Image-Turbo NSFW v2 (community fine-tune by tewea, bf16 source of the popular GGUFs; same loader as below, hash pinned) | generate | Apache-2.0 (card) | 9 steps CFG 0, 1024x1024 in about a minute with the load |
| `beyond-reality-z` | BEYOND REALITY Z-Image 3.0 (community fine-tune of Z-Image-Turbo by Nurburgring; single-file transformer on the Turbo parts, hash pinned) | generate | Apache-2.0 (card) | 12 steps CFG 1, 1024x1024 in 67 s with the load |

**Community LoRAs** (`presets.json` `loras`, per model, up to 3 per job, weight per job; page: Advanced; safetensors only, sha256 pinned and
checked by `launch.py verify`; files under `~/llm-models/image/loras/ID/`): for `z-image-turbo` NSFW MASTER (weight 0.8, licence not
stated), PornMaster v3.5 and CyberRealistic v5 (rank-64 extracts of the Civitai checkpoints by `forbiddenmichael`; PornMaster's terms
forbid selling). Files that carry Kohya-style `alpha` tensors load too: `Generator.lora_state` folds alpha/rank into the weight and drops
the tensors (the Diffusers loader refuses them). Measured 2026-12-12: all three visibly change the same-seed result. They are the only
"custom weights" path besides `beyond-reality-z`; adding another is a registry entry, a download and a hash.

**Upscale engines** (`upscale.engines`, chosen per job): `esrgan` Real-ESRGAN x4plus (1 to 3 s a pass, smooth), `seedvr2-3b` and `seedvr2-7b`
(SeedVR2, ByteDance, Apache-2.0: diffusion restoration that adds real skin, hair and lash detail; the numz standalone CLI pinned to commit
`f736211` by tarball sha256 in the Dockerfile, run as a child process killed when the lease is lost; fp16 weights pinned by sha256; up to
5120 px, VAE tiled). Measured on the 5090 for a 1024x1024 image: 3B to 3840 px in 76 s, 7B sharp to 5120 px in 254 s (both with the model
load), Real-ESRGAN to 3840 px in 15 s. On a face crop Real-ESRGAN is smooth and waxy, 3B adds texture, 7B sharp is crispest. The image
model is freed before either runs. `launch.py fetch` now downloads about 140 GB in all.

Only Qwen Omni is an uncensored fine-tune; the others are the official releases (Z-Image is permissive, klein has a safety filter). The
upscaler adds about 1 to 3 s per pass; a 7680x7680 result is a 53 MB PNG. Each image takes an `interactive` `media` GPU lease
(benchmarks give way at their next safe point, factory runs wait; vLLM is stopped first and started again afterwards, see "Model server"), then goes to the Immich album
"Generated". The lease is granted at the holder's next safe point, so behind a long factory model call an image can wait minutes
(observed: 10 to 20 minutes behind `factory-improve` and a factory change). Code `ops/image/` (service, generator, page, `launch.py`,
`install.sh`), hook `ops/gpu/media_hook.py` with the guard `ops/gpu/vllm_guard.py`, tests `tests/test_image_service.py`, `tests/test_image_launch.py`, `tests/test_vllm_guard.py`.

- Install (from the committed tree): `ops/image/install.sh build`, `install.sh fetch` (about 100 GB for every model into `~/llm-models/image`,
  Qwen and Real-ESRGAN checked against SHA256SUMS and a pinned sha256, the others by file presence), then `install.sh up`. `up` refuses without
  `~/.local/state/gflo-image/immich.env` on the rig (mode 600: `IMMICH_URL`, `IMMICH_API_KEY` with `asset.upload`,
  `album.create`, `album.read`, `albumAsset.create`, `asset.delete` for the page's Delete button and `asset.update` so the photo's
  description can be set; optional `IMMICH_ALBUM`).
- Name and route: `ops/controller/route.sh add image 18200 /health '{"path":"/","status":200,"contains":"Image"}'` (decision 007
  path: DNS, Caddy, revert on failure). The container listens on the mesh address `100.64.0.5:18200` only.
- Description: every photo gets the prompt, a blank line, then `Made with MODEL · preset (steps, CFG, Turbo LoRA) · size · seed N` (plus the negative prompt when one was used; edits
  and upscales say what they came from; an upscale adds a line `Upscaled to N px on the long edge with Real-ESRGAN x4plus`). It is set through the Immich API (needs `asset.update`; without it the job still
  finishes with a visible note) and is also embedded in the PNG (iTXt `Description`, plus `gflo-image` with the settings as JSON), so
  it travels with the file. Source images of edits and upscales are copied per job (`data/src`), uploads kept for the last 20.
- Delete (page button or `DELETE /api/jobs/ID`): the photo goes to Immich's trash first (recoverable there, not forced), then the local copy and the list entry go; when Immich refuses (key without `asset.delete`) nothing is removed and the reason is shown. Verified live 2026-12-12: album 3 to 2 assets.
- Look: `install.sh status`, `install.sh logs`; jobs, prompts, seeds and Immich links `~/.local/state/gflo-image/data/jobs.jsonl` (append-only, one line per state change, survives restarts; the prompt is not stored in Immich); photos kept for
  the last 50 jobs in `data/out/`. A job that shows "upload failed" keeps its photo: fix Immich or the key, press Retry.
- Measured 2026-12-12 (RTX 5090, WSL2, then still the llama.cpp router): with the router holding 31.5 GB, an image request took the lease, the router unloaded (VRAM 31.5 to 1.8 GB), the fast preset made a 1024x1024 image in about 80 s including the model load, the quality preset (35 steps, 1152x768) in about 2 min, the GPU was back at 2.4 GB afterwards. Each lease loads the pipeline again (about 50 s); images queued while one is being made share the load.
- Needs on the rig: `torch` cu128 wheels (Blackwell), `/etc/passwd` mounted read-only (the rig uid must resolve), host pid and network namespaces (lease tracks waiters by pid, the hook reaches the router on 127.0.0.1).
- Roll back: `ops/image/launch.py down` on the rig and `route.sh remove image`.

## Request budgets, hosted roles and runtime grants

Factory modes use one engine: `local` refuses hosted slots, `hybrid` permits a mixture, and `frontier-only` requires
hosted slots throughout. Set `roles.intent`, `planner`, `coder`, `qa` and `researcher` to registry names or
`codex:MODEL`. `role_skills` maps the same slots to trusted local skill files; legacy `skill_file` applies only to
the coder. Request records pin resolved models and skill content hashes and refuse a resume with changed profiles.
Skills under `ops/skills/` are candidates for measured selection, not evidence that a release succeeded.

For external app observations, set trusted `diagnostic_policy_file` to an absolute, owner-owned mode-600 JSON
file outside the candidate. Its schema is `{"version":1,"targets":{"app-operation":{"url":"https://APP/PATH",
"status":200,"contains":"EXPECTED TEXT","phase":"https","commit":"FULL_COMMIT"}}}`. Choose exact targets from
trusted deployment records. The commit is an owner declaration, not an attestation of what that server runs.
The engine pins the policy hash and refuses a changed policy on resume. Models receive target IDs and safe phase
descriptions, never target coordinates or credentials. Policy and cache files stay outside model mounts.

Local workers can call `probe(target)`; hosted coders can return only `{"diagnose":"TARGET_ID"}` to request a
controller observation and continue implementation. Each attempt permits two requests. Recovery can request two
named observations before choosing a repair. Probes are bounded GET operations without redirects or authorization
headers, returning status, body-match and typed DNS/TLS/connect/auth/status/body/timeout failures. Raw response
bodies and headers are withheld. Cached evidence retains its original observation time and declared provenance.
Without an owner policy these external tools are unavailable; workers can still start and test their app over
loopback within one sandbox command. An external diagnostic never substitutes for candidate E2E, staging or HTTPS
release checks. Owner-selected domains and the controller's DNS remain trusted; this is not arbitrary web browsing.

Recovery questions are assessed against the original request, accepted intent and failure evidence. Technical
questions with an existing answer return guidance to the planner; unresolved consequential choices reach the owner.
Internal clarification is bounded. When the same candidate patch and failure recur, another blind retry is refused:
the planner must split remaining work into at least two testable steps. Accepted commits remain in the integration
branch, and every repair still ends with the independent E2E gate. All model calls and observations remain inside
the existing wall deadline and invocation budget.

`request_budget: {max_calls: 140, seconds: 5400}` and `budget_file` configure a persistent cross-process ledger.
Automatic attempts for the same issue/owner-message generation share that file and its invocation cap; the cap counts hosted
(`codex:`) calls only, local calls are recorded but never refused; the wall
deadline counts per attempt (`budget_attempt`, the run id, set by the issue loop; 2026-12-12: a shared 1.5 h deadline
made every retry after one long attempt die at once). Reservations are made before a
model execution, so interrupted calls consume an invocation; unreported usage remains unknown. One hosted CLI
execution can make several provider requests: the invocation limit is not a hard provider token or monetary cap.
Wall time includes controller work and waits, except the time the job's GPU lease spent paused for another job (the
deadline moves on by `gflo/gpu_turn.py paused_between` since the attempt's start; 2026-12-12 builds ran out waiting).
A repository with a slow suite gets more time: each change-queue step measures the base suite, and the attempt is
stretched to at least `SUITE_RUNS` (20) such runs, at most `STRETCH_CAP` (4 h) (`gflo/budget.py stretch`, recorded
under `stretched` in the ledger; 2026-12-13 gflo builds ran out with 2 steps accepted, its suite 5-9 min a run). `GFLO_FACTORY_CONFIG` selects the trusted issue-loop configuration. Since 2026-12-13 (owner: Codex plans and repairs, the local model codes) it is `~/factory/hybrid.json` on the rig (drop-in `hybrid.conf` on acer): `mode: hybrid`, `roles.planner` and `roles.qa: codex:gpt-6.1-sol`, `loop: atoms` (the atom loop, below), request budget 4 h and 80 hosted calls; the local coder runs at the model's highest effort with the publisher's sampling (measured by replaying the factory's own atoms under the old and new settings: `ops/factory/replay.py pick ~/factory/changes OUT`, `run OUT ARM CODER.json [--seed S]`, `compare OUT`; each atom reruns from the commit it was built on, through the factory's own queue) (`role_reasoning: {coder: xhigh}`, `sampling: recommended` = the registry's temperature 1.0, top_p 0.95, top_k 20 instead of greedy decoding, `thinking_budget: null` = no 1024-token thinking cap, `max_tokens: 32768`; owner 2026-12-14; the benchmarks keep the registry level, their own sampling and the cap); a run keeps the config it started with. One build runs on the rig at a time (`GFLO_MAX_BUILDS`, default 1; owner 2026-12-13: three builds sharing the one GPU each took 10-40 h): a new build waits for a round with none running; resumes of a started build are not held back. Self-improvement filing is off (the default since 2026-12-14; owner 2026-12-13: the factory builds features and apps; factory changes are made directly). The old drop-in `no-self-improvement.conf`, a very long interval, did not keep it off: with no stamp yet it ran at once and filed gradrix/gflo#3, which was stopped and closed.
The legacy last-attempt `master_plan.sh` defaults off (`GFLO_MASTER_ON=0`); use hosted role slots for budgeted work.

Hosted execution uses `ops/factory/hosted_call.sh`: isolated workspace/dependencies, OpenAI-only proxy, bounded
container and retained event/usage evidence. The owner login is copied without its refresh token; sandbox changes
are never written back to that login. Refresh or reauthenticate through the owner's normal trusted login path
before starting work if its access token will expire. A detached guardian reaps owned containers/networks after
launcher death. The trusted controller's Docker socket and login paths must never enter a model sandbox.
Native hosted runs use `ops/controller/hosted_auth.sh` to stage a disposable OAuth access profile on the rig before
starting. Only access/id/account fields and an empty refresh token are projected; the owner's login/config remain
on the trusted controller. Preflight requires access-token expiry beyond the configured request wall budget plus
a margin. Per-run mode-600 profiles are deleted when the controller observes a terminal outcome. The rig's pinned
CLI lives under `~/.local/share/gflo/codex/0.177.3/bin`; its path is explicit for noninteractive SSH. Frontier-only
requests take no GPU lease; hybrid/local runs retain the existing factory lease.

Runtime access is separate from build and staging. The owner may install a mode-600 repository-bound policy at
`~/.config/gflo/runtime/OWNER-REPO.json` on the deployment host, naming a service, restricted `gflo-*` network,
private `env_file` and read-only metadata mounts below `/run/gflo`. `ops/apps/runtime.py` validates it; generated
`deploy.json` cannot grant access or override protected environment keys. Keep versioned env files available for
rollback. For atomically refreshed metadata, bind its dedicated directory rather than the replaced file inode.
A service on such a network is reached through its door (2026-12-12, control-plane PR 10: Docker publishes no ports
from an `--internal` network, so the mesh check got "connection refused" while staging, which runs without the grant,
had passed): `serve.py` starts the app with no published port and a trusted forwarder `gflo-svc-NAME-door` on the
default bridge that publishes the mesh port and passes TCP to the app over the runtime network (`serve.DOOR`).

`ops/apps/runtime_zone.sh up` creates the owner-managed isolated runtime network and fixed upstream proxy.
It permits the configured Forgejo and Prometheus endpoints and denies other destinations. A Docker network name
alone does not prove isolation; exercise permitted and denied routes before granting credentials. The optional
`forgejo_gateway.py` sidecar keeps real read/issue PATs outside the app and exposes separate opaque capabilities:
reads, and issue creation only under the configured owner, with existing `factory` plus one kind label. It refuses
other mutations and redirects. Keep its private config out of app mounts; attach it without a published port.
Set the app's Forgejo URL to the sidecar and bypass the proxy only for that internal hostname. An upstream create
timeout can be ambiguous; reconcile the board before resubmitting to avoid duplicate issues.

`runtime_snapshot.py HOME_LAB --out catalog.json` projects committed inventory and declarations into sanitized
version-1 metadata; `--working-tree` is diagnostic. Declarations and unresolved selectors are not live-health
evidence. Retain source commit, warnings and unknown states, and obtain health from actual telemetry.

For self-change qualification, the owner runs `install_qualification.sh --revision FULL_SHA` from an accepted
commit, with a pinned local checker image. The installed suite lives outside the candidate and is never replaced
by a candidate build. `qualify.sh` checks the exact remote head and reports `trusted/outcomes`; the merge controller
requires it in addition to CI and `trusted/paths` for its own repository. The suite is a regression oracle, not a
proof against hostile candidate Python manipulating an in-process test runner.

Experience retrieval distinguishes failures by likely layer and marks causal attribution as unresolved hints.
Only trusted controller `release` events with delivery evidence qualify as successful examples; an engine's
`delivered` flag alone does not. Keep sealed outcome probes outside candidate workspaces, and include all repairs,
waits, infrastructure failures and human interventions when comparing local, hybrid and frontier-only modes.

## Use this checkout remotely

Create `.gflo`, copy the private key through SSH, and forward only the model port:

```sh
mkdir -p .gflo
chmod 700 .gflo
scp monster-gaming-pc.lan:/home/gradrix/.local/state/gflo-router/api-key .gflo/model-key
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

## Factory flow view (unit 30, since 2026-12-13)

`https://factory.ts.vpn.lmgx.site` (mesh only; `ops/factory/flow.py` on the rig, bound to its mesh address, port
18210; `/api.json` is the same data). Per request, active ones first: each build run as a timeline of the engine's
stages (an event marks a stage as it finished, so a stage runs from the previous event to its own; a running build
ends in a "working" span), the steps of every queue round with status, attempts and where their time went (model, from the model server's own
timings, with its generation speed in tokens per second; tools: worker time beyond the model; checks and review; setup
between steps; waiting for the GPU), a per-run total of the same, repairs with their diagnoses, the final check (unmet points), deploy, self-heal, live test, and the loop's own log
for the issue; issues handled without a build (questions) appear by their log. Above them: GPU, router on GPU or CPU,
the GPU lease holder and who waits, disk, the issue loop's last round and hand actions; below: services, gflo
containers and the benchmark queue. It reads no secrets (no run login, runtime env values or configs) and escapes
everything it shows. Install or update: `ops/factory/flow_install.sh` (a transient user unit `gflo-flow`, no
daemon-reload, plus a crontab `@reboot` line); tests `tests/test_flow.py`.

## Atoms: steps for the local coder (product decision 009, since 2026-12-13)

A change-queue step may carry an `atom` (`gflo/atoms.py`): one behaviour, specified by a new failing pytest file the
planner wrote, 1-3 files the coder may change and up to 3 to read (inlined in its prompt), and `max_lines`, the
planner's size estimate. The builder commits the test (it must fail first: a test that already passes marks the atom
"already satisfied" and the queue goes on), measures the suite with `--continue-on-collection-errors` (a red test that
fails at import would otherwise stop the session), and leaves the atom's own tests out of the tolerated failures, so
the usual no-new-failures check accepts the step only when they pass. A guard check (`gflo/recipes/atom_guard.py`)
refuses a changed test file; there is no model review; 2 attempts of at most 20 turns. An atom that is not accepted
or not built leaves no failing test on the branch. Planning (hosted master, repository read-only):

```sh
GFLO_EXTERNAL_IMAGE=IMAGE_WITH_DEPS python3 ops/factory/atoms.py plan --repo DIR --goal goal.txt --out plan.json
python3 ops/factory/atoms.py spec --plan plan.json --repo DIR --out spec.json
python3 -m gflo --config CODER.json queue run spec.json --out OUT
```

`atoms.growth(repo, base, head)` counts code and test lines added and removed, for the growth budget.

**The atom loop** (`ops/factory/loop.py`, tests `tests/test_loop.py`) is the issue loop's build when the factory config
says `"loop": "atoms"` (on the rig's `hybrid.json` since 2026-12-13); otherwise the step engine (`engine.py`) runs.
The planner slot (hosted master) reads the repository read-only in the project's prepared environment and answers the
atoms plus the request's acceptance criteria; the queue builds the atoms with the coder slot; an atom that fails (its
log, status and the atoms not reached), a deploy manifest the deploy refuses, or criteria the final check (qa slot)
finds unmet (a hosted qa slot reads the integration clone itself, untouched files included; a local one gets the patch) go back to the planner, which plans replacement atoms on the work accepted so far (new ids and test paths;
2 revisions, and up to 5 while each final check finds fewer criteria unmet than the one before; rounds `queue`, `queue-r2`, ...). A re-check asks only the criteria the previous check found unmet, against that check's evidence; the met ones carry over, and new problems it notices become `follow_ups` (listed in the pull request), so the bar does not move between checks (control-plane#1 2026-12-14: each check found a new edge case of the same criterion). A delivered loop record carries `verification_version` 2; the issue loop auto-merges version 1 (step engine) and later, and sends older builds to review. Every hosted planner and final-check call gets orientation files inside the clone's `.git/gflo/` (never committed): `map.txt`, each tracked file with its line count and the line of each class and function, and for the final check `change.diff` since base; Codex's sandbox has no git, and one final check spent 44 commands and 2.5M input tokens, partly writing its own git reader. The planner is told the whole deploy.json format (`serve.MANIFEST_SPEC` with its example, which a test runs through the deploy check), and a refused manifest goes back with that format beside the refusal, so one round fixes every field (gflo#4 2026-12-14: a new project's manifest was refused one field per round, start, command, port, until the revisions ran out). The planner is told the coder's sandbox has no network and no browser, so atom tests go through the app's test client; a run that stops hands its failing tests to the next attempt (`earlier_attempts` evidence, newest attempt first and its failure before its plan, so the 9000-character cut drops old plans, not the latest CI failure). Record `engine/record.json`: `plan`, `rounds` (each
with its atoms, `done` and the evidence it answers), `final` (with the commit it checked), `verification`, `outcome`;
`steps.done` merges every round's results for the issue comments and the flow view.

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

New CLI runs require fresh-context local review after executable checks pass. `review_required` is frozen in `task.json`; historical runs keep their original scope. A task author may explicitly set it to `false` for a checks-only experiment, which does not qualify reviewed delivery. A required reviewer cannot silently disappear on resume. One exception: an attempt whose worker finished on its own and changed no files (earlier work already did the step) and whose checks pass is accepted with a `no_change` receipt in place of a review, since there is nothing to review; a worker cut off by its turn or time limits gets the usual review (control-plane#1, 2026-12-13: such a step could never be accepted).

The reviewer receives the objective and the complete candidate when it fits 200,000 source bytes / 1,000 files, with no tools or writable mount. A larger project is reviewed through the files the candidate changed, as computed by the controller; when those exceed the bounds too, changed files are shown as exact-line windows of 40 lines around each changed hunk, with unchanged lines blanked so line numbers stay exact. When even that does not fit, the attempt fails reviewability visibly. Its findings identify source locations, severity, concrete evidence and requested repair. A malformed or invalid review answer (bad JSON, a finding at a path or line not in the reviewed files, a contradictory decision) is retried once with the controller's rejection in the instructions and recorded as a `review_invalid` trace event; a second invalid answer, or a missing review, stops the run. A blocking review returns evidence to the worker for repair, then checks and review repeat. Review alone cannot establish acceptance. Accepted receipts hash both verification and review artifacts; changing/removing them invalidates reported acceptance.

The qualified profile uses medium reasoning for coding, with a requested 1,024-token thinking budget inside a 4,096-token output limit. Fresh review uses the same token limits with a 600-second request timeout for patch review; a timeout fails the attempt rather than the run. The installed llama.cpp profile completed the recorded qualification; actual reasoning-token consumption is not reported separately, and arbitrary OpenAI-compatible servers are not assumed to honor this extension. See the delivery map and qualification evidence for remaining review and documentation limitations.

A worker can call `question` for a consequential missing product decision; a reviewer can also return `needs_input`. The run stops with its question and retained evidence. Repeated `resume` does not invent an answer or spend another attempt. Resolve the product choice in a new explicit task contract and create a new run; an in-place answer/revision API is not implemented yet.

### Project regression checks

The current Python stdlib sandbox runs `python -B -m unittest discover -s tests` whenever the candidate contains a `tests/` directory, in addition to the immutable external acceptance commands. Both run read-only and offline with bounded execution. A failing generated test blocks acceptance and returns its output to repair; a model's claim that its tests passed is not evidence. External acceptance and fresh review are still required. Other stack profiles must supply their own test execution when introduced.

## Idle state (maintenance mode)

Since 2026-10-15 the `gflo-model` container was stopped so the GPU was free; it, `ops/model.py` and `local-vllm` were removed on 2026-12-15 (vLLM serves qwen4, see "Model server"). Old experiment directories, trial images and stopped vLLM containers were removed from the rig. `local-vllm`, the rollback target, was removed by mistake that day and recreated stopped from the recorded definition (`.scratch/5090-model-study/inventory.json`: same image, command, volumes, port and restart policy); `~/.local/state/gflo-model/rollback.json` now names the new container id. Flags not captured in that inventory, if any, are not reproduced. Old branches are kept as `archive/*` tags on GitHub. Disk cleanup 2026-12-11 (owner approved): Docker build cache, the superseded llama.cpp image (pre-5729afe), the SGLang dev image and `~/llm-models/inkling2-mini-hf` (unused HF copy) removed, 210 → 291 GB free; `local-vllm`, its vLLM v0.28 image and `gflo-model` kept as rollback targets. Models that lose their unit 25 roles (gpt-oss-120b, haru-122b, qwen3-coder-next so far, 158 GB) are to be deleted once the roles are settled (owner, 2026-12-11); their sha256 stay in the registry.

### Request engine (unit 26b, 2026-12-11)

`python3 ops/factory/engine.py run REQUEST_FILE --repo REPO --out OUT --config CONFIG` turns a plain-language request
into a change: intent (objective, acceptance criteria, or one question for the owner), a plan of at most 6 small steps,
the steps through the change queue (`gflo queue run`: each step built on an integration branch with no-new-failures
acceptance and review), then a final check of the whole patch against the acceptance criteria. Each stage is recorded
in `OUT/record.json` and `OUT/events.jsonl` before the next starts; rerunning the same command continues; `engine.py
show OUT` replays the run. When a round of steps stops, a repair (planner slot, at most 2 rounds) reads the failed
step's result, acceptance message and log, diagnoses it, and retries or replans the remaining steps as a new queue
round on top of the accepted work (`OUT/queue-r1`, `-r2`; packages may be declared), or asks the owner one question;
only then is the build stopped. Every repair receives `used_step_ids`, the complete sorted set of IDs from the
original plan and all earlier repairs, including failed steps and steps that never ran. It must choose fresh IDs;
the controller still rejects reused IDs with one corrective retry. A rejected final check is repaired the same way,
from its unmet criteria. The final check sees
the whole change file by file (code and tests before stylesheets, images and lock files) up to half its model's
context, is told the names of files that did not fit, and judges criteria that only a running system can show by the
code that implements them, naming what the owner should check after merging. Outcomes: delivered, rejected, stopped, needs owner. Steps may not change dependency
manifests (the environment is prepared from them), so the plan lists the packages the change needs (at most 8, plain
PyPI requirements); with `--add-dependencies` (always from `request.py`) they are committed to the manifest before
the first step and every step is told what is available; without it such a plan stops with one question for the owner.
The packages are installed only inside the sandboxed resolver and appear in the pull request for the owner to review. Roles come from the
factory config (`ops/factory/modes.py`); hosted masters (hybrid) wait for unit 26d. The source repository is only
read, except for that dependency commit (refused when its manifest has uncommitted edits); the result is branch
`gflo/queue` of the last round's integration clone (record `integration`). On the rig run it under a factory lease (`gpu-lease run --class factory --`).

### GPU scheduling health

The Factory page links to `/gpu`. Queue order follows lease priority, with parked jobs shown last. The event log
records queue, handover, idle, resume, release and reap transitions from updated clients. Grant percentiles cover
completed queue waits in the last 2,000 transitions. A release only ends a lease. Check the owning runner's task
results for completion. Older clients may omit transitions until their next restart.

On either native Linux or WSL2, use the same Linux user, Python 3.10+, local filesystem with flock, procfs and
CLOCK_BOOTTIME. Install from a committed checkout on the controller with `ops/gpu/install.sh`,
`ops/factory/flow_install.sh` and `ops/gpu/monitor_install.sh`. Set GFLO_RIG for both SSH installers and
GFLO_FLOW_BIND to the private mesh IP when moving hosts. Also set GFLO_RIG in the controller user's
`~/.config/gflo/gpu-monitor.env` for the timer. The controller needs user systemd with linger, SSH and the
existing ntfy token. GFLO_NTFY_URL, GFLO_NTFY_TOPIC, GFLO_NTFY_TOKEN_FILE and GFLO_GPU_URL override defaults.
The rig needs the existing gflo.prom collector every 30 seconds. Check that nvidia-smi works in the collector's
PATH after migration. No GPU device path or WSL command is required by the scheduler.

### A rig on native Linux

What a host needs before the installers above work (checked 2026-12-20 on Ubuntu Server 26.04; the suite passes on its
Python 3.14):

- An RTX 50 card needs NVIDIA's open modules. Ubuntu's `linux-modules-nvidia-620-open-generic` with
  `nvidia-headless-no-dkms-620-open` and `nvidia-utils-620` is signed, so Secure Boot can stay on. Then
  `nvidia-container-toolkit` and `nvidia-ctk runtime configure --runtime=docker`.
- A power limit in a system unit ordered before `docker.service` (`nvidia-smi -pl WATTS`), so no model runs uncapped.
- `net.ipv4.ip_nonlocal_bind=1` when services publish on a mesh address: Docker starts before the mesh is up.
- `loginctl enable-linger USER`, and no desktop: it takes VRAM from the model (`--gpu-memory-utilization` 0.93).
- Moving an existing rig: keep the user name, uid and home path (units, virtual environments and container mounts hold
  them), stop all writers before the last copy, and keep `~/.local/state`, `~/factory`, `~/gflo-apps`, `~/skills-lab`.
  Save the images too: `gflo-image` installs unpinned packages and nightly vLLM images can leave the registry.
  To keep image ids, use the same Docker image store on both hosts (`features.containerd-snapshotter`).
- Then `ops/models/fetch_qwen4.sh` (or copy the weights and run it with `--check`) and `ops/models/vllm_serve.sh up`.

The controller samples every 30 seconds. Amber means runnable demand, GPU below 10% and unchanged observed
decode, prompt and output counters. Five minutes with the same quiet holder and phase raises a warning.
A runnable wait of 30 minutes raises a separate warning for image and factory work; batch work (skills lab, replays) takes turns by design and warns only after 3 hours (2026-12-15: eight pings a night for lab cells taking turns). A job whose GPU a stricter request took while it worked on the CPU stays parked until its next safe point, as a lender does: until 2026-12-15 it was granted back at once and held an unused GPU while others waited (6.6 min seen). Missing utilization or a sample gap over 90 seconds
invalidates continuity. Five minutes of monitor failures or missing readings also notifies the owner.
Check `systemctl --user status gflo-gpu-monitor.timer` and `journalctl --user -u gflo-gpu-monitor` on the
controller. On the rig inspect `gpu-lease status`, `~/.local/state/gpu-lease/events.jsonl` (one 2 MB rotation)
and the worker's own log. Low utilization cannot prove a deadlock or identify the GPU consumer. Never revoke
a live lease based on silence alone. Skills Lab terminates only its own relay on shell exit after Harbor,
allowing two seconds for TERM before KILL. Hosted calls and Harbor setup mark the lease idle for lending.

Skills Studio keeps completed rows of interrupted local jobs, keyed by model, repeat, case and arm.
Two restarts without progress are allowed. A confirmed local lease wait timeout gets one more turn at
the back of the queue, up to 30 additional minutes. For interrupted older local jobs, a generic scheduler
failure with at least 1,800 seconds waiting, zero execution time, no tokens and no output is treated as
a probable queue timeout. The row retains prior_error and prior_wait_s. The retry counts toward total
waiting time and consumes the retry allowance even if interrupted. Completed jobs are left alone.

### Workbench evaluation

The Skills home groups the Studio catalog, Pi trials and Factory coder reports. The previous report stays at
`/benchmarks`. A Studio version identifies text. A Pi or Factory revision fingerprints the complete skill
directory or ordered bundle, including supporting files. Matching names alone cannot establish equivalence.
Legacy runs have no fingerprint. Keep generated builds on their separate origin.

For component screening use `labplan.py new NAME --arms sflo --ablate` with the usual suite and model arguments.
This schedules the bundle, individual components and leave-one-out controls. These research experiments stop
before hosted judging or publication. Compare a component's omission with the full bundle on the same tasks.
A reference to SKILL.md does not prove a successful read.

For an explicitly authorized local coder comparison on the rig, use a fresh private output directory per
candidate, split and configuration. Use a local model config without hosted reviewers. Run from the GFLO tree.

```sh
out="$HOME/skills-lab/factory/$EXPERIMENT"
python3 ops/factory/replay.py pick "$CHANGES" "$out" --limit 40
gpu-lease run --name skills:coder --class batch -- \
  python3 -m ops.factory.skillbench "$out" "$CODER_JSON" ops/skilllab/skills/waydriver-lite --repeats 3
```

Resume only the second command. The runs alternate baseline and skill by atom and repetition. Acceptance here
means the Factory accepted the atom. It does not measure a complete delivery. Only factory-report.json is read
by the Workbench. Keep configurations, clones and trajectories private. Use separate, unseen changes for
confirmation. A task may have several related atoms, so corroborate gains across independent changes.

The efficiency screen requires at least 20 tasks, repeated complete observations, the lower bounds of both
90% paired intervals within two percentage points of parity or better, a negative upper bound for total token
change and fewer total tokens per success. Input and output have equal weight. This is a screening heuristic.
A promising result requires independent validation before adoption.

### Comparing local roles and complete requests

Under the same batch lease as the coder replay, run
`python3 -m ops.factory.rolepairs ROLE ITEMS LOCAL_CONFIG SKILL_DIR OUT --repeats 3`.
Use a fresh private OUT beneath ~/skills-lab/factory. The config must use local roles throughout.
QA accepts a qa_items directory and reports correct-patch and defective-patch accuracy separately.
Researcher uses the research builder's items.json directory and scores correct answers. Planner uses the
plan builder's directory and scores file F1. These are isolated role probes using the existing role harness.
Use the lower-case role names qa, researcher, planner or delivery.

For delivery, ITEMS is a private JSON object keyed by request ID. Each value carries an absolute local repo
path in repo, a full commit ID in commit and request text in request. Both arms run the Factory engine in
fresh clones with no origin. Only the coder receives the candidate. A delivery requires a verification
receipt. The report counts repair rounds and requests for owner input. It does not publish changes.
Operator interruptions and service failures need investigation before interpreting stopped runs.
Resume using identical inputs. Use independent requests from different changes for confirmation.

The planner prioritizes held-out confirmation over search at equal operator priority. Set paused to true in
an experiment to keep its artifacts and defer further actions. Setting screen.reserve to the requested heldout
count reserves unseen tasks from the remaining pool before any more screening. Reserved comparisons end
without hosted judging or publication. A run with fewer than three distinct tasks is a pilot.
Studio release history describes Studio only. Factory adoption remains a separate operator decision.

### Factory atom workers

The Factory atom loop, atom replay and paired coder studies default to Pi for local coding.
Explicit worker selections remain available for comparison. Hosted coder roles use Codex.
Generic GFLO jobs keep their existing worker. The planner and QA roles are configured separately.

On the rig, build the image before activating a changed Pi bridge. Run
`bash ops/factory/pi_image.sh` from the checkout with Docker, jq and the Skills Lab
Node 22.24.0 / Pi 1.10.0 cache installed. An optional first argument points at an
equivalent Node prefix. The build uses a pinned Debian base and needs no package install.
Verify with `GFLO_TEST_PI=1 python3 -m unittest discover -s tests -p test_pi_atom.py`.
Keep the previous image for in-flight snapshots. A missing image fails the attempt.
To compare against the original Python worker set `"worker":"gflo"` explicitly.

Each attempt runs Pi agent-core in a disposable, unprivileged container without a network,
host mounts, credentials or shell tool. It receives the atom prompt, previous attempt evidence,
declared inputs, tool definitions and any approved coder skill text via stdin. The controller
brokers model calls, enforces file scope, and invokes the independent verifier. The trajectory
records the image ID on first contact. The control desk shows observed worker runtimes.
Coder skills come from role_skills.coder or confirmed skill_evidence. No optional skill is
selected by default. Keep replay directories separate from historical host Pi measurements.

Set `"public_docs": true` in the trusted Factory configuration to add the docs tool.
It retrieves up to three named references per attempt via a separate gflo-webtool
container in the research zone. Python standard library module names and the curated
entries in `gflo/public_docs.py` map to fixed public HTTPS pages. The local search
string, task and workspace stay on the controller. No arbitrary URL, browsing session,
private service, package installation or write access is granted. Pages are untrusted
and can change. Omit this option for offline replays and frozen skill comparisons.

### Local Factory specialists

For an atom build set mode to `local`, model to `qwen4-35b`, worker to `pi`,
`specialists` to true and remove hosted role overrides. The controller sets the
model when it starts an issue. The separate pipeline self-healer uses a hosted
reviewer. For an entirely local run keep `GFLO_MASTER_ON=0`, `GFLO_HEAL_ON=0`
and `GFLO_IMPROVE_EVERY_S=off`. These settings leave ordinary repair rounds,
CI, service health checks, automatic rollback and the live browser check in place.

* The researcher uses named references like python.datetime in the request or
  configured references when public_docs is enabled. Only the planner gets its notes.
* The test_designer sees the request before the plan. It can supply a standard-library
  Python check of the public interface or explicitly skip an unspecified interface.
  Its program runs in a read-only offline sandbox, never on the controller. A failure
  is evidence for replanning. Treat a failing generated check as a possible test defect.
* Planner, Pi coder, QA and explorer use separate contexts. Configured role skills
  and role_thinking_budget entries apply only to the selected role. Reusing the same
  model across roles can still reproduce the same reasoning errors.
* The release check binds the QA verdict, integration check and probe digest to the
  integration commit before the controller pushes. A skipped probe is recorded as such.
  The control desk shows metered calls and tokens by role where available.

On a local server with a chat-compatible /tokenize endpoint, enable
`use_server_context` to request the remaining context after the formatted input
and a 256-token template margin. The model may finish earlier. The wall deadline
and per-attempt turn limits still apply. The invocation budget limits hosted calls,
not local calls. Existing benchmark protocols do not opt in automatically.

Run the independent CLI and service trials from the checkout on the rig. Use
a fresh output directory per case or reuse the same directory to resume.
The selected config supplies local inference settings. Neither trial invokes
Forgejo, hosted roles, self-healing or deployment.

```sh
for case_name in csv service; do
  ~/.local/bin/gpu-lease run --class factory --name "factory:trial-$case_name" -- \
    python3 ops/factory/team_trial.py "$HOME/factory/trial-$case_name" \
      "$HOME/factory/local.json" --case "$case_name" || break
done
```

Inspect engine/events.jsonl, engine/request-budget.json and independent.json.
A delivered verdict alone is insufficient. Require a passing independent report.
The CSV fixture checks UTC boundaries, quoted fields, decimal rounding, errors and
preserving existing output. The service fixture checks the WSGI contract, input
validation, replay, independent state and concurrent reservations.

### Compact context and temporary computation

Factory specialists pass bounded acceptance criteria and summaries of connected
steps to the assigned Pi coder. They do not forward other workers' full tests,
the independent probe, credentials or conversations. The controller checks hashes
on actual input files. Only check can request acceptance.

Set `scratch_python` to true in a trusted coder config to expose the python tool.
Each call runs for at most ten seconds in an offline, read-only Docker workspace
containing plain text copies of declared files. Only temporary storage is writable.
No changes persist. The controller returns the last 4,000 output characters.
The tool does not authorize host shell access or dependency installation.

To measure small noncoding tasks on the rig, use
`~/.local/bin/gpu-lease run --class factory --name factory:tool-trial -- python3 ops/factory/tool_trial.py ~/factory/local.json ~/factory/tools-new.jsonl`.
Use a fresh output file. For each task and seed, compare inline versus inline with
Python versus file-backed Python at high effort. Compare low, high and xhigh only
within the file-backed arm. Report accuracy, token costs and time separately.
This is a screening study. It cannot establish the best coding or QA setting.

On exhaustion, the planner receives the failed test and bounded worker reports.
After two revisions a specialist test reviewer can authorize one additional
revision by identifying a contradiction and quoting the fixture. The original
acceptance criteria, independent probe and request budget still apply.

Generated Python tests must compile. Runtime behavior is assessed in the sandbox.
Avoid rejecting tests by source patterns inferred from a failed example.
Treat a task used to change the harness as a regression case. For a transfer
claim, freeze the harness and compare it on unseen requests with independent
checks, including failed attempts, GPU time and tokens per verified success.

### Pi worker context

The Factory atom loop enables `atom_context`, `scratch_python` and `project_probe` for Pi coders.
Set any of these to false in the controller config to disable it. Direct worker and
benchmark configs retain their previous defaults. The initial plan and repair
rounds receive the same tool inventory as the worker. A local planner can also
see a bounded list of eligible tracked paths omitted from the source snapshot.

Each attempt includes its current file inventory, short files, immutable test,
turn limit and verifier runtime when bound. Use `search` for literal matches and
`lines` for 1-based pages. Full `read` remains available for declared files.
Retries rebuild these views from retained edits. Existing task records without
a source boundary retain their original objective. The scratch Python tool uses
current snapshots in a separate offline container with no project dependencies.
On demand, `project_probe` runs a shell script for up to 20 seconds in a
separate offline sandbox with the bound runtime and dependencies. It sees
read-only copies of declared files only. Installed commands vary by image.
Use `request_context` to report missing capabilities to the planner after
failure. This grants no network or new packages.
Use `check` to verify in the project environment. A scratch result never counts
as acceptance. Tool availability is recorded in the scope event in the trajectory.

### Paired Factory evaluation

Run from an immutable checkout on the rig. The runner constructs a local-only
Pi configuration from the loopback endpoint, key path, image and sampling
settings. It drops hosted role overrides. Use a fresh private output directory.

```sh
~/.local/bin/gpu-lease run --class factory --name factory:paired -- \
  python3 ops/factory/factory_bench.py ~/factory/paired-01 \
  ops/factory/transfer.json ~/factory/hybrid.json --repeats 2
```

Each JSON case has a unique id, request and independent Python oracle. Supply
trusted evaluation cases. Both arms extend an isolated seed with app.version()
returning "1". Each oracle must fail on that seed. It runs offline in Docker,
outside the model conversation. The specialist arm adds a blind test designer,
integration checks and conditional reviews. Both arms use scoped Pi context,
offline Python and a final hidden check. No publishing or deployment occurs.

The output includes the suite, schedule, source and registry fingerprint,
per-run evidence, JSONL results and aggregate paired outcomes. Failed attempts
contribute to cost. Missing usage suppresses tokens per success. Active time
includes CPU work and excludes recorded lease pauses. It is not GPU kernel time.
Check completed rows against the manifest before comparing interrupted runs.
Keep unseen cases private. Cases used for tuning become regressions.

Pi workers can report one missing context item per attempt with request_context.
The planner receives this evidence when the atom fails. Only another validated
plan can change the next worker's declared files. All contextual Pi builds
receive producer and consumer handoffs. In local specialist mode, if earlier
repairs exhausted the ordinary allowance before the first integration failure,
a reviewer may justify one further round by citing an added line and explaining
the implementation error. The original probe, QA and wall deadline still apply.

### Sizing an atom plan

Plan length, acceptance count, nonempty behaviour descriptions and positive
line estimates have no fixed upper bound in the atom validator. The line count
is an estimate. Acceptance still checks every criterion. Each Pi worker gets
its declared files and the full criteria. The queue commits long objectives
through standard input. For compatible local model servers, structured_plan
requests a JSON schema for the planner. The paired evaluation enables it.

Split work by independently testable behaviour. Each step retains its own
scope (three writable files, three additional inputs, up to two superseded
tests). The Pi file boundary of 256000 bytes also applies to generated test
files and the independent probe. Repository snapshots and diagnostic excerpts
are bounded. A complete plan with all its tests still has to fit a model
response and its repairs have to fit the context window and request deadline.

### Atom monitor and milestone trials

Open /control#atoms on the private Factory host. Select a project or recent
issue run, then an atom to inspect individual attempts in reverse order.
Turn numbers group observed tools. Failed tool results and final verification
are separate. The view refreshes every 15 seconds. A pending model call can
include a scheduler wait. GPU and VRAM readings describe the rig. The desk
reports observed worker times and tokens, with gaps for missing telemetry.
It never renders tool arguments, tool results or private probe code.

For an isolated local trial use an immutable snapshot on the rig and a fresh
folder under ~/factory/projects. Keep the case and model configuration outside
the seed checkout. No Forgejo ticket, PR, service deployment or live inventory
access is needed.

```sh
~/.local/bin/gpu-lease run --class factory --name factory:pulse -- \
  python3 ops/factory/project_run.py ~/factory/projects/pulse \
  ops/factory/dashboard_trial.json ~/factory/hybrid.json
```

The runner accepts only the local model profile from factory_bench. One
outline drives sequential atom builds and a shared budget. Each accepted head,
criterion list and changed file list becomes project history for the next
milestone. Repeat the command with identical inputs to resume a checkpoint.
An independent sandbox check runs after the final stage. This is an evaluation
path and does not change the default issue workflow.

### Inspecting and extending a project

Open /control#atoms and select the project. Follow the stage, repair and file
links to locate a failing attempt. File links indicate shared paths, not proven
causation. Inspect the corresponding private verification record, trajectory
and Git diff before assigning cause. Active time excludes recorded GPU waits
where available. It is elapsed time, not measured GPU compute.

Under a Factory lease on an immutable local runner, try dispatch_trial.json
as a fresh project or extend a verified dashboard with an isolated clone.

```sh
~/.local/bin/gpu-lease run --class factory --name factory:history -- \
  python3 ops/factory/project_run.py ~/factory/projects/history \
  ops/factory/history_trial.json ~/factory/hybrid.json \
  --parent ~/factory/projects/pulse --prior-case ops/factory/dashboard_trial.json
```

Only one generation of extension is supported. Both independent probes must
pass. The worker receives accepted project history without the probe scripts.
No candidate is published.

The planner ranks tracked Python modules using definitions, docs and import
edges. The index reads up to 2,000 files and 8 MiB from HEAD. Full source
stays within 80 files and 120,000 bytes. Large local project trials also
ask the planner for up to four paths from the catalog. Normal builds retain
static ranking. Workers can call symbols on their scoped files, including edits.
Run PYTHONPATH=. python3 ops/factory/navigation_bench.py in a disposable
checkout to compare source inclusion against path order on CPU. Record HEAD
and the Python version. Inclusion alone does not demonstrate a correct fix.

### Distributed CPU verification

Run `make cpu-check` from the controller after publishing GFLO main. This
opt-in job verifies the public commit at HEAD. It ignores uncommitted changes
and refuses unpublished commits. Use `make check` for local edits.

Five disposable Docker workers split the discovered cases in round-robin order.
One runs on the controller and four share the Azure VM. Set GFLO_CPU_SHARDS=2
for one worker per machine. Shared class and module fixtures stay together.
Each worker reports a digest of the complete ordered test inventory. The
controller rejects disagreements. All receive the same Git archive over stdin
and run the pinned image without container network or host mounts. Each may
use two CPUs, with 3300 MiB per Azure worker and 2 GiB locally. The controller needs GitHub access and
Docker over SSH. No service is installed. No GPU lease is needed.

If the remote process fails before reporting its test inventory, the controller
retries that shard locally. A test failure or incomplete result after startup
fails the run. Check the exit codes, test counts and skips. As with make
check, Docker-dependent tests require separate rig verification.

Use `make cpu-check-live` on the controller to also post aggregate status
over SSH to the rig for /control. The latest run appears on the control desk
and atom monitor. Reports contain only revision, worker, state, elapsed time
and counts in ~/factory/cpu-checks. The view marks overdue running shards
as stale. Reporting is best effort and independent of the test verdict.

For pre-publication checks run `ops/factory/cpu_check.sh --staged`. This
sends the staged Git tree to the same workers, including unpublished tracked
source. Ignored and unstaged changes are excluded. Never stage secrets.
Enable this path for the installed pre-commit hook in a trusted checkout
with `git config --local gflo.azureCheck true`. Set it to false to restore
the local working-tree check. Workers use low relative CPU shares so other
services take precedence under contention. Public HEAD checks are unchanged.

The opted-in commit hook prefers parallel local execution when the Linux
controller has at least five CPUs, one-minute load below half its CPU count
and at least 12 GiB available. These are conservative starting thresholds.
Set GFLO_CPU_PLACEMENT to local or distributed to override placement.
Explicit make targets default to distributed execution.

### CPU pool for Factory tools and Skills Lab reports

Run `ops/controller/cpu_pool.sh install` on Acer from a verified commit.
It installs gflo-cpu-pool.service in the user manager and opens private
reverse SSH Unix sockets on the rig. The SSH destinations are the rig and
azure-vm. Both CPU hosts need the pinned Factory Python image. Acer needs
socat. The worker code directory contains only the installed helper modules.
Each request gets an offline container. The bootstrap stages files into
temporary storage and drops privileges before running any supplied Python.
The repository, credentials and Docker socket are never mounted.

The rig owns ~/factory/cpu-pool/nodes.json. Per host, slots control admitted
work and kinds lists python (scoped scratch tool), index (tracked source
graph), and comparison (Skills Lab display batches). The installer preserves
existing configuration. Add comparison to existing nodes on upgrade.
Stop gflo-cpu-pool.service to withdraw remote capacity. Removing nodes.json
returns calls directly to the original local path. Local execution is also
the overflow path if all slots are occupied. Model calls, final verification,
Harbor cells, benchmark judgments and publishing remain on their original hosts.

Placement uses the median of recent successful timings, compressed request
size, available slots, host load and free memory. Errors in transport or
decoding cool down that host for the capability and retry locally. A valid
nonzero Python exit is returned to the worker. /control shows slot use and
recent dispatches, including probes. No request bodies are stored in the
pool ledger. The CPU verification command above retains its own shard planner.

### Overlapping Pi atoms

The Factory loop enables one successor for local contextual Pi coding. Set
`overlap_atoms: false` in the request config to serialize the queue. Standalone
queue specs opt in with `"overlap": true`. Existing runs retain their spec.

For adjacent atoms with disjoint writes and no cross-reads, the successor
can prepare its failing test and baseline in a disposable clone while Pi
checks a candidate. Explicit upstream handoffs and test updates stay serial.
The second worker may launch once the first has finished coding and passed
its tool check. Both workers still require normal acceptance. Integration
stays ordered and requires matching Git trees, test content and input provenance.
A retry or rejection invalidates the preview. Discarded calls still count
against the shared budget. Ordinary resumes retain the exclusive runner lock.

The atom monitor and queue.json show whether a run or only preparation was
reused. Launch lead measures worker startup before predecessor completion.
Measure end-to-end savings separately with serial controls on the same base.

### On-demand runtimes

`project_probe` defaults to the current project's prepared sandbox. Its optional
`runtime` selects a disposable stock Python or Node sandbox from the controller's
pinned images. Each decision applies to a single tool call. Use
`"probe_runtimes": []` to allow only the project runtime, or disable
`project_probe` entirely. The existing network, time, mount and resource
restrictions apply to every choice. No image pulls, new packages or network
permissions are granted. A grant authorizes an attempt and the exit code
reports whether the command worked. Only fixed labels reach the atom monitor.

### Solo Pi comparison

Run from a frozen tree on the rig with the same verified dispatch seed,
local coder configuration and prepared Python environment as the Factory trial.

```sh
bash ops/factory/controls/run.sh OUT DISPATCH_PROJECT CODER_CONFIG_JSON FROZEN_TASK_JSON
python3 ops/factory/controls/report.py OUT
```

The two controls change run order and use a separate lease for each arm.
The solo worker uses the pinned Pi core with an offline writable shell, a
controller-managed continuation summary when reply space drops below 32K,
and feedback from the public suite. It has no separate planning or QA models.
The skill arm adds only the bundled factory-solo instructions. Each project
starts clean and sees the request. The controller runs the hidden feature
and dispatch regression probes after delivery. Inspect changes to existing
tests before counting a win. Record incomplete runs and missing usage.
Treat a single sweep as directional. Repeat on new tasks before changing
default routing. This does not benchmark stock Pi CLI extensions.

### Large repository control and local follow-up

With PYTHONPATH set to the frozen controller root, run
`python3 ops/factory/codebase_trial.py ARM OUT SEED CONFIG` under a Factory lease,
once each for factory, solo and skill. Use the same clean pre-change GFLO
checkout and local config. The public gate focuses on the benchmark report
and new tests. The Git-dependent test is excluded in the offline runtime.
Compare the hidden probe and prior-behavior checks separately.

`bash ops/factory/study_install.sh` installs the committed controller on the rig.
It requires the private local model config and prepared environment binding
at ~/factory/pi-local34.json and ~/factory/task71.json. The hourly crontab
entry marked gflo-study checks completed local comparisons. Only a full trio
of solo, skill and Factory results on the same base with both checks and
usage reported can trigger a review. A recorded terminal error or stop also
counts as an outcome, with any absent check left explicitly unscored.
A single locked batch job runs only for a new aggregate snapshot, at most
once per six hours. The review and prototype share 24 local model calls and
a 900-second request budget. No model-selected host commands or live changes.
Inputs, plan, candidate, events and focused smoke results live under
~/factory/study/runs by snapshot digest. Local operator caveats can go in
runs/annotations.json. Treat every proposed conclusion and change as untrusted.
Review candidate differences and validate separately before promotion.
A failed attempt stays recorded and does not retry the same snapshot automatically.
To disable future ticks, remove only the gflo-study entry from the rig user's
crontab. The controller source stays pinned until reinstalled.

### Factory recovery and service measurements

Request, engine and queue checkpoints use atomic replacement. A run lock
serializes duplicate starts. The prepared Git head and target are recorded
before publishing. On restart, publishing checks the exact remote branch.
A conflicting head requires operator review. Reconciling only looks for an
open PR with the exact source repository, branch, head SHA and target main.
The controller limits automatic resumes and leaves unresolved publication
on the same run. Inspect the repository and all PR states before acting.
If Forgejo accepted nothing and the reviewed head is still correct, the
operator may open that exact PR manually. Resume the original request command
against the same output directory to reconcile. Never reset a receipt just
because a response timed out. A closed or merged PR requires separate review.

Dashboard submissions store an opaque pending operation ID in browser storage
under a digest. The server persists receipts under FACTORY/.submissions.
Check delivery with the original message in the original browser profile.
A missing marker in the bounded lookup is inconclusive. Inspect the complete
Forgejo thread and closed issues before any manual resolution. Losing both
the browser key and the short server duplicate window can defeat deduplication.

The delivery panel groups observed issue runs by exact request, issue and base.
A verified PR requires a version 2 acceptance receipt. Timings cover observed
steps, and deployment status is a historical receipt. Missing costs and
unmatched runs suppress tokens per verified request. Manual interventions
come from recorded controller actions. Experiments stay out of these totals.
See scheduler decision 018 for temporary batch turns and limits on latency.

During upgrades the checkpoint CLI keeps the previous turn length for callers
without a drained admission signal until they return from explicit idle.
The relay reserves concurrent requests under the admission lock and only
takes a checkpoint after the last in-flight request completes. The GPU page
shows priority turns and the longest current wait separately from grant history.

### Private skill lifecycle

Use `labplan.py new NAME --local-lifecycle --model MODEL --arms build-verify --n 24 --k 3`
for a private evaluation. Use an unused experiment name. The regular Skills Lab runner compares
the registered single-directory arm with no skill. It checks promising gains and suspected regressions
again on held-out tasks. This lane invokes neither the hosted judge nor publication.

Policy defaults for both splits require at least ten distinct tasks, three repeats, valid rewards, no
exceptions, verified reads on every skill trial, matching fingerprints, identical runtime settings,
disjoint task names, a directional paired score interval and a two-sided exact sign test on per-task
pass-count changes (p ≤ 0.05). The sign test ignores ties. These are selection rules, not a guarantee
of improvement. Repeated screening across skills can yield false positives. A hold leaves any prior
decision intact. Inspect the experiment's `lifecycle` field for each outcome.

Set `local_skill_registry` to the lab's `local-skills` directory and `managed_role_skills` to a
map from role to candidate skill directory on the Factory host. Only an active record for the exact
model name and directory digest enables a managed role skill. Retirement disables that automatic
selection on subsequent role resolution. Explicit role skills keep precedence. Keep experiments,
the selection directory and configuration outside model-writable workspaces. No source is deleted.

### Continuous implementation checks

Run `ops/factory/continuous_install.sh` from a committed checkout to install a native user timer.
The timer runs one comparison after boot and ten minutes after the last pair finishes. It needs a
lingering user, local model service, gpu-lease and the existing Python 3.12 slim image. It runs only
on the private rig. It never resumes old Skills Lab cells, sends hosted requests or releases code.

A 60-pair block interleaves ten Python tasks and three alternating-order repetitions. Factory
compares the scoped atom worker with and without contextual navigation. Skills compares the same
worker with and without one inline skill, rotating skills between blocks. Inputs vary between
blocks. The prompt digest checks injection only. An isolated container receives candidate code
and inputs. The controller compares output with reference results outside the container.
The first five examples are visible. All 65 include mutation checks on input lists.
These are exploratory step-level trials and do not qualify a skill or an entire build.

Both private review pages show the current block, not the signed baseline. Refresh for status.
Inspect `systemctl --user status gflo-continuous.timer gflo-continuous.service` on the rig.
Receipts and the partial pair live in `~/.local/state/gflo-continuous`. A busy lease defers work.
A completed arm survives restart. Three caught infrastructure failures invalidate the pair
and advance the queue. A service timeout kills the unit and retries on the next tick.
Touch STOP in this separate directory to pause between runs. Remove it to resume.
Disable with `systemctl --user disable --now gflo-continuous.timer`. Keep the old lab STOP separate.
