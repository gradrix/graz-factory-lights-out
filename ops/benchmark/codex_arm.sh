#!/usr/bin/env bash
# External baseline on acer: Codex CLI with a hosted model (default gpt-6-luna) on the public gflo coder tasks, scored on
# the rig with the same visible checks and hidden tests as the local models (ops/benchmark/external.py).
#
#   ops/benchmark/codex_arm.sh [--model M] [--effort E] [--repeats N] [--out RIG_OUT] [--timeout-min T] [--commits C1,C2]
#
# Privacy: only the manifest group whose source is gflo (a public repository) is fetched; other repositories' tasks never
# reach a hosted model. Hidden tests are not fetched: acer gets task.json and the base snapshot only.
# Python never runs on acer: Codex and every command it runs live in a python:3.12 container with the task's frozen
# dependencies (copied from the rig's environment store) on PYTHONPATH. The container has network access (Codex needs the
# API); the prompt forbids installs and fetches, and the score is taken offline on the rig in the frozen environment.
# Auth: the ChatGPT login in ~/.codex/auth.json is copied into a private CODEX_HOME per run and copied back only if Codex
# refreshed it and the host copy did not change meanwhile (refresh tokens rotate).
# Resumable: a run with a meta.json of status done or timeout is kept; errors (quota, network) are run again.
set -euo pipefail

RIG=${GFLO_RIG:-monster-gaming-pc.lan}
MODEL=gpt-6-luna EFFORT=medium REPEATS=3 TIMEOUT_MIN=40 OUT= ONLY=
while [ $# -gt 0 ]; do
  case $1 in
    --model) MODEL=$2; shift 2;; --effort) EFFORT=$2; shift 2;; --repeats) REPEATS=$2; shift 2;;
    --out) OUT=$2; shift 2;; --timeout-min) TIMEOUT_MIN=$2; shift 2;; --commits) ONLY=$2; shift 2;;
    *) echo "unknown argument $1" >&2; exit 2;;
  esac
done
OUT=${OUT:-rolebench/u25/external-$MODEL}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
STATE=${GFLO_EXTERNAL_STATE:-$HOME/.local/state/gflo-external}/$MODEL-$EFFORT
CODEX_BIN=$(dirname "$(readlink -f "$(command -v codex)")")
HARNESS="codex-cli-$(codex --version | awk '{print $2}')/$EFFORT"
IMAGE=${GFLO_EXTERNAL_IMAGE:-python:3.12}
mkdir -p "$STATE/tasks" "$STATE/patches"

# Tasks: the public group only, without hidden tests.
group=$(ssh "$RIG" 'jq -c ".small[] | select(.source==\"gflo\")" ~/gflo-bench/manifest.json')
tasks=$(jq -r .tasks <<<"$group"); commits=$(jq -r '.commits[]' <<<"$group")
[ -z "$ONLY" ] || commits=$(tr , "\n" <<<"$ONLY" | grep -Fxf <(printf "%s\n" $commits) || true)
[ -n "$commits" ] || { echo "no public gflo group in the rig manifest" >&2; exit 1; }
for c in $commits; do
  rm -rf "$STATE/tasks/$c"; mkdir -p "$STATE/tasks/$c"  # the rig has no rsync: tar over ssh
  ssh "$RIG" "tar -C gflo-bench/$tasks/$c -cf - repo task.json environment.txt" | tar -C "$STATE/tasks/$c" -xf -
  env=$(cat "$STATE/tasks/$c/environment.txt")
  [ -d "$STATE/envs/$env" ] || { mkdir -p "$STATE/envs/$env" && ssh "$RIG" "tar -C gflo-bench/envs/$env/deps -cf - ." | tar -C "$STATE/envs/$env" -xf -; }
done

prompt() {  # the task objective with the factory's working rules (no installs, no network, tests as the task says)
  cat <<EOF
You are working on a Python repository checked out in /workspace (the current directory). Make the change described
below in /workspace, in a way that is general and consistent with the codebase, including the regression tests it asks for.
Rules: do not install anything and do not use the network (no pip, no git fetch or clone, no web lookups); the project's
dependencies are already importable. Do not commit; leave your changes in the working tree. When the change is complete
and its tests pass, stop.

Task:
$(jq -r .objective "$1/task.json")
EOF
}

auth_sum() { sha256sum "$1" | cut -d' ' -f1; }

run_one() {  # commit repeat
  local c=$1 r=$2 dir=$STATE/patches/$c/r$2
  if [ -f "$dir/meta.json" ] && jq -e '.status=="done" or .status=="timeout"' "$dir/meta.json" >/dev/null; then return 0; fi
  rm -rf "$dir"; mkdir -p "$dir"
  local work; work=$(mktemp -d "$STATE/work.XXXXXX")
  cp -a "$STATE/tasks/$c/repo" "$work/workspace"
  mkdir -m 700 "$work/codex-home"
  local host_before; host_before=$(auth_sum ~/.codex/auth.json)
  install -m 600 ~/.codex/auth.json "$work/codex-home/auth.json"
  printf 'model = "%s"\nmodel_reasoning_effort = "%s"\napproval_policy = "never"\n' "$MODEL" "$EFFORT" > "$work/codex-home/config.toml"
  prompt "$STATE/tasks/$c" > "$work/prompt.txt"
  local env; env=$(cat "$STATE/tasks/$c/environment.txt")
  local started rc=0; started=$(date +%s.%N)
  timeout --kill-after=60 "$((TIMEOUT_MIN * 60))" docker run --rm -i --name "gflo-codex-$c-r$r" \
    --user "$(id -u):$(id -g)" --memory 4g --cpus 2 --pids-limit 512 \
    -e HOME=/tmp/home -e CODEX_HOME=/codex-home -e PYTHONPATH=/opt/deps -e PYTHONDONTWRITEBYTECODE=1 \
    -e PATH=/opt/codex/bin:/usr/local/bin:/usr/bin:/bin \
    -v "$CODEX_BIN:/opt/codex/bin:ro" -v "$STATE/envs/$env:/opt/deps:ro" \
    -v "$work/codex-home:/codex-home" -v "$work/workspace:/workspace" -w /workspace \
    --tmpfs /tmp:rw,size=512m "$IMAGE" \
    codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --ephemeral --json \
      -C /workspace -o /codex-home/last.md - < "$work/prompt.txt" > "$dir/events.jsonl" 2> "$dir/stderr.log" || rc=$?
  docker rm -f "gflo-codex-$c-r$r" >/dev/null 2>&1 || true
  local elapsed; elapsed=$(awk -v a="$started" -v b="$(date +%s.%N)" "BEGIN{printf \"%.1f\", b-a}")
  # Auth refreshed inside the run: keep the new tokens unless the host copy changed meanwhile.
  if [ "$(auth_sum "$work/codex-home/auth.json")" != "$host_before" ] && [ "$(auth_sum ~/.codex/auth.json)" = "$host_before" ]; then
    install -m 600 "$work/codex-home/auth.json" ~/.codex/auth.json.gflo-new && mv ~/.codex/auth.json.gflo-new ~/.codex/auth.json
  fi
  cp "$work/codex-home/last.md" "$dir/last.md" 2>/dev/null || true
  git -C "$work/workspace" add -A >/dev/null 2>&1
  git -C "$work/workspace" diff --cached --binary HEAD > "$dir/patch.diff"
  local status=done
  [ $rc -eq 124 ] || [ $rc -eq 137 ] && status=timeout
  [ $rc -ne 0 ] && [ $status = done ] && status=error
  # Token use summed over the turns Codex reported.
  jq -s --arg status "$status" --argjson rc "$rc" --argjson elapsed "$elapsed" --arg harness "$HARNESS" --arg model "$MODEL" '
    [.[] | select(.type=="turn.completed") | .usage // {}] as $u
    | {status: $status, exit_code: $rc, elapsed_s: ($elapsed*10|round/10), harness: $harness, model: $model,
       turns: ($u|length),
       input_tokens: ([$u[].input_tokens // 0]|add // 0), cached_input_tokens: ([$u[].cached_input_tokens // 0]|add // 0),
       output_tokens: ([$u[].output_tokens // 0]|add // 0), reasoning_tokens: ([$u[].reasoning_output_tokens // 0]|add // 0)}
    + (if $status == "error" then {error: "codex exit \($rc)"} else {} end)' "$dir/events.jsonl" > "$dir/meta.json" \
    || jq -n --arg rc "$rc" '{status: "error", exit_code: ($rc|tonumber), error: "unreadable events"}' > "$dir/meta.json"
  rm -rf "$work"
  echo "$(date +%T) $c r$r $status rc=$rc $(stat -c %s "$dir/patch.diff") bytes"
}

for r in $(seq 1 "$REPEATS"); do
  for c in $commits; do run_one "$c" "$r"; done
done

# Score on the rig with the current HEAD's code (git archive snapshot, as ops/rig_rolebench.sh does).
rev=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive --format=tar HEAD | ssh "$RIG" "mkdir -p ~/gflo-mm/$rev && tar -x -C ~/gflo-mm/$rev"
ssh "$RIG" "mkdir -p ~/$OUT/patches"
tar -C "$STATE/patches" --exclude events.jsonl --exclude stderr.log -cf - . | ssh "$RIG" "tar -C ~/$OUT/patches -xf -"
ssh "$RIG" "cd ~/gflo-mm/$rev && nice python3 ops/benchmark/external.py score ~/gflo-bench ~/$OUT $MODEL ~/$OUT/patches --harness '$HARNESS'"
