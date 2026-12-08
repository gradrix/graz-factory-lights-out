# GFLO

Local software factory: task + repo + acceptance checks → sandboxed local-model worker → reviewed patch. Overview: `README.md`; design: `docs/architecture.md`.

## Where things are

- **Current effort: role-based multi-model factory** (product decision 003, 2026-12-08; supersedes maintenance mode, decision 016): role benchmark first (design: decision 017), then a factory around its results, reusing GFLO parts. Map `.scratch/multimodel/map.md`, delivery `.scratch/multimodel/delivery.md`; discovery measurements `.scratch/.sflo/17-multimodel-rethink/run.md`. The old model gate (`make rig-gate`, `docs/model-upgrade.md`, `~/gflo-bench` rebuilt by `make rig-bench` from `ops/benchmark/seed/`, passphrase `.gflo/bench-passphrase`) stays; its mined tasks feed the role suites.
- Previous effort (Oct 2026, proof of concept): route `docs/roadmap.md`, frontier `.scratch/autonomy/delivery.md`, decisions index `.scratch/autonomy/map.md`. Decision records for both efforts: `docs/decisions/`.
- Core loop: `gflo/runner.py` (state, acceptance), `gflo/worker.py` (model/tool loop; opt-in navigation aids, map tool `gflo/recipes/repo_map.py`), `gflo/mini_worker.py` (mini-swe-agent alternative worker), `gflo/sandbox.py` (Docker execution), `gflo/__main__.py` (CLI), `gflo/taskinit.py` (`gflo task init`: change task with no-new-failures acceptance, `gflo/recipes/suite_acceptance.py`). Reviewers: `gflo/review.py` (default), `gflo/ensemble.py` (opt-in). Test factory: `gflo/testfactory.py` + `gflo/recipes/test_acceptance.py`, overnight queue `gflo/overnight.py`. Change queue (phase 4): `gflo/queue.py` (`gflo queue run`). Environments: `gflo/prepare.py`, `gflo/environment.py`, recipes in `gflo/recipes/` (`python-project/resolve.py` resolves real repositories).
- Rig operations, model serving, rollback: `docs/operations.md`, `ops/`. Multi-model serving: `ops/serve.py` (llama.cpp router `gflo-router`, endpoint 127.0.0.1:18000) with the model registry `ops/models/registry.json`; models under `~/llm-models` on the rig. Delivery-rate tooling: `ops/delivery/`; model gate: `ops/benchmark/gate.py`, `ops/rig_gate.sh`; benchmark seed: `ops/benchmark/bench.py`, `ops/rig_bench.sh`. Role benchmark: `ops/benchmark/rolebench.py` (roles coder, qa; subsets `ops/benchmark/rolebench.json`; QA items `ops/benchmark/qa_items.py`; rig launcher `ops/rig_rolebench.sh`), pinned skills and arms `ops/skills/`, worker `skill_file` config (`gflo/worker.py` `skill_prompt`).

## Checks

- Never run Python on this host. `make check` runs the suite in a `python:3.12` container; Docker-executing tests skip there (`tests/docker_support.py`).
- `make rig-check` runs the full suite on `monster-gaming-pc.lan` from a `git archive` snapshot. `make rig-gate LABEL=name [ARGS=--smoke]` runs the model gate there in the background; `make rig-bench` rebuilds its benchmark (`docs/model-upgrade.md`). Two `test_browser` seed-reader subtests fail there by known issue 10.
- Pre-commit hook: `git config core.hooksPath .githooks` (runs `make check` when Python files change).

## Working rules

- The model runs on the rig (`gflo-model` container, one slot). Before launching rig work, check nothing else is using it (`ssh monster-gaming-pc.lan 'ps -eo pid,etime,cmd | grep -E "gflo|ensemble"'`).
- Experiments get one run note per phase (`.scratch/.sflo/<unit>/run.md`), with failures kept. Don't create per-trial admission/hash/score file sets.
- This repository is public on GitHub; the user's other repositories (home-lab, dendrite, ...) are private. Mined tasks, objectives, hidden tests and run transcripts from them stay under `.gflo/` (ignored) or on the rig; commit only aggregate results.
- Never push, merge or deploy generated changes into the user's other repositories, except through the factory's guarded path once the matching rung's guard is proven (product decision 004: L2 branches, L3 canary, L4 production). Security testing only against systems the user owns.
