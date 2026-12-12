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
jq -e '.tokens.refresh_token == "new"' "$fixture/auth.json" >/dev/null
[ -f "$fixture/out/events.jsonl" ] && [ -f "$fixture/out/last.md" ]
grep -q -- '--internal' "$fixture/log"
grep -q -- 'workspace:/workspace:ro' "$fixture/log"
grep -q -- '--read-only --cap-drop ALL --security-opt no-new-privileges' "$fixture/log"
grep -q -- 'rm -f gflo-hosted-' "$fixture/log"
grep -q -- 'network rm gflo-hosted-' "$fixture/log"
# Concurrent owner login wins over a per-run refresh.
HOSTED_PROBE_RACE=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 5 rw python:3.12 ''
jq -e '.tokens.refresh_token == "other-login"' "$fixture/auth.json" >/dev/null
HOSTED_PROBE_FAIL=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 5 ro python:3.12 ''
jq -e '.status == "error" and .usage == null and .exit_code == 42' "$fixture/out/meta.json" >/dev/null
HOSTED_PROBE_WAIT=yes "$repo/ops/factory/hosted_call.sh" "$fixture/workspace" "$fixture/out" /dev/null test medium 1 ro python:3.12 ''
jq -e '.status == "timeout" and .usage == null' "$fixture/out/meta.json" >/dev/null
printf 'isolated launcher probe passed\n'
