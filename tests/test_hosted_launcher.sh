#!/usr/bin/env bash
# Offline transport probe: no Docker daemon, provider or real credentials touched.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
mkdir -p "$fixture/bin" "$fixture/workspace" "$fixture/out"
cat > "$fixture/bin/codex" <<'STUB'
#!/bin/sh
exit 0
STUB
cat > "$fixture/bin/docker" <<'STUB'
#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >> "$HOSTED_PROBE/log"
if [ "$1" = run ] && [ "$2" = --rm ]; then
  [ "${HOSTED_PROBE_FAIL:-}" != yes ] || exit 42
  [ "${HOSTED_PROBE_WAIT:-}" != yes ] || sleep 10
  home=
  for arg in "$@"; do
    case $arg in *:/codex-home) home=${arg%:/codex-home};; esac
  done
  [ -n "$home" ] || exit 9
  jq -e '.tokens.refresh_token == ""' "$home/auth.json" >/dev/null
  printf '{"decision":"pass"}\n' > "$home/last.md"
  printf '{"tokens":{"refresh_token":"new"}}\n' > "$home/auth.json"
  [ "${HOSTED_PROBE_RACE:-}" != yes ] || printf '{"tokens":{"refresh_token":"other-login"}}\n' > "$GFLO_CODEX_AUTH"
  cat <<'EVENTS'
{"type":"turn.completed","usage":{"input_tokens":12,"cached_input_tokens":3,"output_tokens":7}}
{"type":"turn.completed","usage":{"input_tokens":5,"cached_input_tokens":1,"output_tokens":2}}
EVENTS
fi
STUB
chmod +x "$fixture/bin/"*
printf '{"tokens":{"refresh_token":"old"}}\n' > "$fixture/auth.json"
export PATH="$fixture/bin:$PATH" HOSTED_PROBE="$fixture" GFLO_CODEX_AUTH="$fixture/auth.json"
"$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 5 ro python:3.12 ''
jq -e '.status == "done" and .usage.input_tokens == 17 and .usage.output_tokens == 9 and .usage.reasoning_output_tokens == null' "$fixture/out/meta.json" >/dev/null
jq -e '.tokens.refresh_token == "old"' "$fixture/auth.json" >/dev/null
[ -f "$fixture/out/events.jsonl" ] && [ -f "$fixture/out/last.md" ]
grep -q -- '--internal' "$fixture/log"
grep -q -- 'workspace:/workspace:ro' "$fixture/log"
grep -q -- '--read-only --cap-drop ALL --security-opt no-new-privileges' "$fixture/log"
grep -q -- 'rm -f gflo-hosted-' "$fixture/log"
grep -q -- 'network rm gflo-hosted-' "$fixture/log"
# Candidate mutation never persists; a concurrent trusted owner login is untouched.
HOSTED_PROBE_RACE=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 5 rw python:3.12 ''
jq -e '.tokens.refresh_token == "other-login"' "$fixture/auth.json" >/dev/null
HOSTED_PROBE_FAIL=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 5 ro python:3.12 ''
jq -e '.status == "error" and .usage == null and .exit_code == 42' "$fixture/out/meta.json" >/dev/null
HOSTED_PROBE_WAIT=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 1 ro python:3.12 ''
jq -e '.status == "timeout" and .usage == null' "$fixture/out/meta.json" >/dev/null
# An independent guardian removes owned resources even if the launcher cannot run its trap.
before_cleanup=$(grep -c 'network rm gflo-hosted-' "$fixture/log")
HOSTED_PROBE_WAIT=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/killed" /dev/null test medium 30 rw python:3.12 '' >"$fixture/killed.log" 2>&1 &
launcher=$!
for _ in $(seq 1 50); do
  [ -d "$fixture/killed" ] && grep -q 'run --rm.*workspace:/workspace' "$fixture/log" && break
  sleep .1
done
sleep .3
kill -KILL "$launcher"
wait "$launcher" 2>/dev/null || true
for _ in $(seq 1 50); do
  [ "$(grep -c 'network rm gflo-hosted-' "$fixture/log")" -gt "$before_cleanup" ] && break
  sleep .1
done
[ "$(grep -c 'network rm gflo-hosted-' "$fixture/log")" -gt "$before_cleanup" ]
printf 'isolated launcher probe passed\n'
