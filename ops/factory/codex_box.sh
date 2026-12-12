#!/usr/bin/env bash
# One Codex CLI run in a box, shared by the hybrid master (master_plan.sh) and self-healing (heal.py):
#   ops/factory/codex_box.sh ro|rw WORKSPACE PROMPT_FILE LAST_MESSAGE_OUT [TIMEOUT_MIN]
# The container's only way out is a proxy that passes TLS to OpenAI hosts (ops/benchmark/codex-egress.squid.conf); the
# owner's ChatGPT login is copied in per run and a refreshed login is kept (as in codex_arm.sh); with GFLO_CODEX_AUTH (a
# login the controller staged on the rig, ops/controller/hosted_auth.sh) that file is used and nothing is copied back. WORKSPACE is mounted
# read-only (ro) or writable (rw); Codex's own sandbox does not work inside a container. Secrets never go in: callers
# hand over a workspace without vault contents or secret-looking files (owner 2026-12-10).
# Environment: GFLO_CODEX_MODEL (gpt-6.1-sol), GFLO_CODEX_EFFORT (medium), GFLO_EXTERNAL_IMAGE (python:3.12), GFLO_DOCKER.
# Exits 0 with Codex's last message in LAST_MESSAGE_OUT, or 1 with the reason on stderr.
set -euo pipefail
MODE=$1 WORKSPACE=$2 PROMPT=$3 LAST=$4 TIMEOUT_MIN=${5:-20}
HERE=$(cd "$(dirname "$0")/../.." && pwd)
MODEL=${GFLO_CODEX_MODEL:-gpt-6.1-sol} EFFORT=${GFLO_CODEX_EFFORT:-medium}
IMAGE=${GFLO_EXTERNAL_IMAGE:-python:3.12}
SQUID=ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029
DOCKER=${GFLO_DOCKER:-docker}
case $MODE in ro) mount="$WORKSPACE:/workspace:ro" ;; rw) mount="$WORKSPACE:/workspace" ;; *) echo "mode is ro or rw" >&2; exit 1 ;; esac

work=$(mktemp -d "${TMPDIR:-/tmp}/gflo-codex.XXXXXX")
egress=gflo-codex-egress-$$
cleanup() { $DOCKER rm -f "$egress" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT

$DOCKER network inspect gflo-codex >/dev/null 2>&1 ||
  $DOCKER network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated gflo-codex >/dev/null
$DOCKER network inspect gflo-codex-out >/dev/null 2>&1 || $DOCKER network create gflo-codex-out >/dev/null
$DOCKER run -d --name "$egress" --network gflo-codex-out --ulimit nofile=65536 \
  -v "$HERE/ops/benchmark/codex-egress.squid.conf:/etc/squid/squid.conf:ro" "$SQUID" >/dev/null
$DOCKER network connect gflo-codex "$egress"

mkdir -m 700 "$work/codex-home"
install -m 600 "${GFLO_CODEX_AUTH:-$HOME/.codex/auth.json}" "$work/codex-home/auth.json"
printf 'model = "%s"\nmodel_reasoning_effort = "%s"\napproval_policy = "never"\n' "$MODEL" "$EFFORT" > "$work/codex-home/config.toml"
codex=$(command -v codex || true)  # the loop's systemd PATH has no ~/.local/bin (2026-12-11: "codex" not found)
[ -n "$codex" ] || codex=$HOME/.local/bin/codex
[ -x "$codex" ] || { echo "codex not found" >&2; exit 1; }
codex_bin=$(dirname "$(readlink -f "$codex")")
rc=0
timeout --kill-after=60 "$((TIMEOUT_MIN * 60))" $DOCKER run --rm -i --name "gflo-codex-$$" \
  --user "$(id -u):$(id -g)" --memory 4g --cpus 2 --pids-limit 512 --network gflo-codex \
  -e HTTPS_PROXY="http://$egress:3128" -e HTTP_PROXY="http://$egress:3128" -e NO_PROXY= \
  -e HOME=/tmp/home -e CODEX_HOME=/codex-home -e PATH=/opt/codex/bin:/usr/local/bin:/usr/bin:/bin \
  -v "$codex_bin:/opt/codex/bin:ro" -v "$work/codex-home:/codex-home" -v "$mount" -w /workspace \
  --tmpfs /tmp:rw,size=512m "$IMAGE" \
  codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --ephemeral -C /workspace -o /codex-home/last.md - \
  < "$PROMPT" > "$work/events.log" 2>&1 || rc=$?
if [ -z "${GFLO_CODEX_AUTH:-}" ] && [ -f "$work/codex-home/auth.json" ] && ! cmp -s "$work/codex-home/auth.json" ~/.codex/auth.json &&
   jq -e '.tokens.refresh_token | type == "string" and length > 0' "$work/codex-home/auth.json" >/dev/null 2>&1; then
  install -m 600 "$work/codex-home/auth.json" ~/.codex/auth.json.gflo-new && mv ~/.codex/auth.json.gflo-new ~/.codex/auth.json
fi
[ "$rc" = 0 ] || { echo "codex exited $rc: $(tail -c 400 "$work/events.log")" >&2; exit 1; }
cp "$work/codex-home/last.md" "$LAST" 2>/dev/null || { echo "codex gave no answer" >&2; exit 1; }
