#!/usr/bin/env bash
# Read-only view of the lab for the factory (unit 23a): runs on acer (trusted side) and writes a few Markdown files
# that the factory's researcher reads like any other repository snapshot (list, read, grep). The model never sends a
# query: the Prometheus queries and Forgejo listings are the fixed set below, so it cannot ask for anything else, and
# nothing here holds a secret (no tokens, no vault, no URLs with credentials). Used by ops/controller/issues.sh.
# Usage: infra_snapshot.sh DIR   Environment: PROMETHEUS_URL, FORGEJO_API, FORGEJO_TOKEN_FILE, GFLO_TOPIC.
set -euo pipefail
DIR=${1:?usage: infra_snapshot.sh DIR}
PROM=${PROMETHEUS_URL:-http://node-1.ts.vpn.lmgx.site:9090}
API=${FORGEJO_API:-https://git.ts.vpn.lmgx.site/api/v1}
TOKEN_FILE=${FORGEJO_TOKEN_FILE:-$HOME/.local/state/forgejo/gradrix-token}
TOPIC=${GFLO_TOPIC:-gflo-factory}
mkdir -p "$DIR"
now=$(date -u +%Y-%m-%dT%H:%MZ)

q() {  # QUERY → the result vector as JSON lines; empty when Prometheus is down (the page then says so)
  curl -sf -m 20 "$PROM/api/v1/query" --data-urlencode "query=$1" | jq -c '.data.result[]?' 2>/dev/null || true
}
api() { curl -sf -m 20 -H "Authorization: token $(cat "$TOKEN_FILE")" "$API/$1"; }
up_word() { jq -r 'if .value[1] == "1" then "up" else "**DOWN**" end'; }

{
  echo "# Lab services ($now)"
  echo
  echo "From Prometheus on node-1 (blackbox probes every 30 s). One line per check: host, check, state."
  echo
  echo "## Services (TCP/HTTP probes)"
  q 'probe_success{job="services"}' | jq -r '"- \(.metric.instance) · \(.metric.service // .metric.module) · \(if .value[1] == "1" then "up" else "**DOWN**" end)"' | sort
  echo
  echo "## Hosts (node exporter reachable)"
  q 'up{job="node"}' | jq -r '"- \(.metric.instance) · \(if .value[1] == "1" then "up" else "**DOWN**" end)"' | sort
  echo
  echo "## SSH"
  q 'probe_success{job="ssh"}' | jq -r '"- \(.metric.instance) · \(if .value[1] == "1" then "up" else "**DOWN**" end)"' | sort
  echo
  echo "## Certificates (days left)"
  q 'min by (instance, service) ((probe_ssl_earliest_cert_expiry{job="certs"} - time()) / 86400)' | jq -r '"- \(.metric.instance) \(.metric.service) · \(.value[1] | tonumber | floor) days"' | sort
} > "$DIR/services.md"

{
  echo "# Alerts firing now ($now)"
  echo
  alerts=$(q 'ALERTS{alertstate="firing"}' | jq -r '"- \(.metric.alertname) · \(.metric.instance // "") \(.metric.service // "") · severity \(.metric.severity // "?")"' | sort)
  echo "${alerts:-None.}"
} > "$DIR/alerts.md"

{
  echo "# Hosts: load and space ($now)"
  echo
  echo "| host | CPU busy % (5 min) | memory used % | fullest disk used % |"
  echo "|---|---|---|---|"
  cpu=$(q '100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))')
  mem=$(q '100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)')
  disk=$(q 'max by (instance) (100 * (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs"}))')
  for h in $( (echo "$cpu"; echo "$mem"; echo "$disk") | jq -r '.metric.instance' 2>/dev/null | sort -u); do
    pick() { jq -r --arg h "$h" 'select(.metric.instance == $h) | .value[1] | tonumber | floor' <<<"$1" | head -1; }
    echo "| $h | $(pick "$cpu") | $(pick "$mem") | $(pick "$disk") |"
  done
} > "$DIR/hosts.md"

{
  echo "# Factory rig ($now)"
  echo
  echo "The rig (monster-gaming-pc) runs the local models and the benchmark queue."
  echo
  echo "## GPU"
  q 'gflo_gpu' | jq -r '"- \(.metric.field): \(.value[1])"'
  echo
  echo "## GPU lease (who holds the GPU, who waits)"
  lease=$(q 'gflo_gpu_lease' | jq -r '"- \(.metric.name) · class \(.metric.class) · \(if .metric.role == "holder" then "holds the GPU" else "waiting, place \(.value[1])" end)"')
  echo "${lease:-Nobody holds the GPU.}"
  echo
  echo "## Model server"
  q 'gflo_router_up' | jq -r '"- router: \(if .value[1] == "1" then "up" else "**DOWN**" end)"'
  loaded=$(q 'gflo_router_model == 1' | jq -r '"- loaded: \(.metric.model)"')
  echo "${loaded:-- no model loaded}"
  echo
  echo "## Benchmark queue"
  q 'gflo_queue_up' | jq -r '"- queue runner: \(if .value[1] == "1" then "running" else "stopped" end)"'
  q 'gflo_queue_remaining_minutes' | jq -r '"- queued work: about \(.value[1] | tonumber | floor) minutes"'
  q 'gflo_queue_finished' | jq -r '"- jobs \(.metric.state): \(.value[1])"'
  q 'gflo_queue_job_eta_minutes{state="running"}' | jq -r '"- running job: \(.metric.name), about \(.value[1] | tonumber | floor) minutes left"'
  q 'gflo_job' | jq -r '"- GPU process type: \(.metric.kind)\(if .metric.name != .metric.kind then " (\(.metric.name))" else "" end)"'
} > "$DIR/factory.md"

{
  echo "# Forgejo: factory repositories ($now)"
  echo
  for repo in $(api "repos/search?q=$TOPIC&topic=true&limit=50" | jq -r ".data[].full_name" || true); do  # a failed listing leaves a gap, not an error
    echo "## $repo"
    echo
    echo "Open issues:"
    api "repos/$repo/issues?state=open&type=issues&limit=50" | jq -r '.[] | "- #\(.number) \(.title) [\([.labels[].name] | join(", "))]"' || echo "- (could not list)"
    echo
    echo "Open pull requests:"
    prs=$(api "repos/$repo/pulls?state=open&limit=50" | jq -r '.[] | "- #\(.number) \(.title) (\(.head.ref) → \(.base.ref))"' || echo "- (could not list)")
    echo "${prs:-- none}"
    echo
    echo "Checks on main: $(api "repos/$repo/commits/main/status" | jq -r 'if (.statuses // []) == [] then "none" else "\(.state) (\([.statuses[] | "\(.context): \(.status)"] | join(", ")))" end' 2>/dev/null || echo unknown)"
    echo
  done
} > "$DIR/forgejo.md"

cat > "$DIR/README.md" <<EOF
# Lab view ($now)

A read-only picture of the owner's home lab, taken just before this question was answered (before it joined the GPU
queue, so its own GPU request is not in factory.md). Files:
services.md (every probed service, up or down), alerts.md (alerts firing now), hosts.md (CPU, memory, disk per host),
factory.md (the GPU rig: GPU, lease, loaded model, benchmark queue), forgejo.md (open issues, pull requests and checks in
the factory repositories). For how a service is configured, read the home-lab snapshot.
EOF
