#!/usr/bin/env bash
# One isolated Codex invocation. Arguments are controller-owned, never model output.
set -euo pipefail
workspace=$1 out=$2 prompt=$3 model=$4 effort=$5 seconds=$6 access=$7 image=$8 deps=${9:-}
repo=$(cd "$(dirname "$0")/../.." && pwd)
name=gflo-hosted-$(cat /proc/sys/kernel/random/uuid)
network=$name-net proxy=$name-proxy outbound=$name-out
auth=${GFLO_CODEX_AUTH:-$HOME/.codex/auth.json}
bin=$(dirname "$(readlink -f "$(command -v codex)")")
[ -r "$auth" ] || { echo "Codex login file is unavailable" >&2; exit 2; }
work=$(mktemp -d)
command -v setsid >/dev/null  # the detached cleanup guardian is a required executor capability
cleanup() {
  set +e
  docker rm -f "$name" "$proxy" >/dev/null 2>&1 || true
  docker network rm "$network" "$outbound" >/dev/null 2>&1 || true
  # Candidate tools can write their private login copy. Never propagate it to the owner.
  rm -rf "$work"
  if [ -n "${guardian:-}" ]; then kill "$guardian" 2>/dev/null || true; wait "$guardian" 2>/dev/null || true; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
# Survive an abruptly killed launcher/controller: Docker containers outlive a disconnected CLI.
parent_start=$(awk '{print $22}' "/proc/$$/stat")
setsid bash -c '
  trap "exit 0" TERM INT
  while [ -r "/proc/$1/stat" ] && [ "$(awk '\''{print $22}'\'' "/proc/$1/stat")" = "$2" ]; do sleep 1; done
  docker rm -f "$3" "$4" >/dev/null 2>&1 || true
  docker network rm "$5" "$6" >/dev/null 2>&1 || true
  rm -rf "$7"
' -- "$$" "$parent_start" "$name" "$proxy" "$network" "$outbound" "$work" </dev/null >/dev/null 2>&1 &
guardian=$!
mkdir -p "$out"
chmod 700 "$work"
mkdir -m 700 "$work/home"
# Only a short-lived access credential enters the sandbox, never the owner's refresh capability.
# Refresh happens through the owner's normal trusted login, outside all candidate code.
jq 'if .tokens then .tokens.refresh_token = "" else . end' "$auth" > "$work/home/auth.json"
chmod 600 "$work/home/auth.json"
printf 'model = "%s"\nmodel_reasoning_effort = "%s"\napproval_policy = "never"\n' "$model" "$effort" > "$work/home/config.toml"
docker network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$network" >/dev/null
docker network create "$outbound" >/dev/null
docker run -d --pull never --name "$proxy" --network "$outbound" --ulimit nofile=65536 \
  -v "$repo/ops/benchmark/codex-egress.squid.conf:/etc/squid/squid.conf:ro" \
  ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029 >/dev/null
docker network connect "$network" "$proxy"
args=()
[ -z "$deps" ] || args+=(-v "$deps:/opt/deps:ro" -v "$deps:/node_modules:ro" -e PYTHONPATH=/opt/deps)
mount="$workspace:/workspace"
[ "$access" != ro ] || mount="$mount:ro"
started=$(date +%s)
rc=0
timeout --kill-after=5 "$seconds" docker run --rm --pull never -i --name "$name" \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 4g --cpus 2 --pids-limit 512 --network "$network" \
  -e HTTPS_PROXY="http://$proxy:3128" -e HTTP_PROXY="http://$proxy:3128" -e NO_PROXY= \
  -e HOME=/tmp/home -e CODEX_HOME=/codex-home -e PYTHONDONTWRITEBYTECODE=1 \
  -e PATH=/opt/codex/bin:/usr/local/bin:/usr/bin:/bin \
  -v "$bin:/opt/codex/bin:ro" -v "$work/home:/codex-home" -v "$mount" -w /workspace \
  "${args[@]}" --tmpfs /tmp:rw,size=512m "$image" \
  codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check --ephemeral --json \
  -C /workspace -o /codex-home/last.md - < "$prompt" > "$out/events.jsonl" 2> "$out/stderr.log" || rc=$?
docker rm -f "$name" >/dev/null 2>&1 || true
[ ! -f "$work/home/last.md" ] || cp "$work/home/last.md" "$out/last.md"
status=done
if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then status=timeout
elif [ "$rc" != 0 ]; then status=error; fi
jq -s --arg status "$status" --argjson rc "$rc" --argjson elapsed "$(($(date +%s)-started))" '
  [.[] | select(.type == "turn.completed")] as $turns |
  {status:$status, exit_code:$rc, elapsed_s:$elapsed, turns:($turns|length),
   usage: (if ($turns|length) == 0 then null else
     reduce ["input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens"][] as $key
       ({}; .[$key] = (if all($turns[]; (.usage[$key]|type) == "number")
                      then [$turns[].usage[$key]]|add else null end)) end),
   error: (if $rc != 0 then "codex exit \($rc)" else null end)}' "$out/events.jsonl" > "$out/meta.json" ||
  printf '{"status":"error","usage":null,"error":"unreadable events"}\n' > "$out/meta.json"
