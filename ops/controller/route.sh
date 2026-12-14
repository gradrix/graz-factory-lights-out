#!/usr/bin/env bash
# Route a factory-built service at https://NAME.ts.vpn.lmgx.site (product decision 007). Trusted side: runs on acer,
# called by the issue loop after ops/apps/serve.py put the service live on the rig's mesh address.
#
#   route.sh add NAME PORT HEALTH SMOKE_JSON
#   route.sh remove NAME              the line goes, applied and checked the same way (exit 0 also when not listed)
#
# Adds one line to home-lab ansible/group_vars/all/factory_services.yml (a separate clone, never the owner's working
# tree), commits and pushes it, applies the headscale role to node-1 (DNS record, Caddy route; the role validates the
# Caddyfile before switching), then checks the new name and the lab's core names. When anything stops answering the
# commit is reverted, pushed and applied again, and the core names are checked once more. Exit 0: routed (or already
# routed); 1: not routed, lab restored; 2: not routed and the lab did not answer after the restore (page the owner).
# Environment: GFLO_HOMELAB_CLONE, GFLO_HOMELAB_REMOTE, GFLO_VAULT_PASS, GFLO_ROUTE_CORE (space-separated URLs),
# GFLO_ROUTE_WAIT_S, GFLO_ANSIBLE (the playbook command, replaced in tests).
set -euo pipefail
CLONE=${GFLO_HOMELAB_CLONE:-$HOME/.local/state/gflo/home-lab}
REMOTE=${GFLO_HOMELAB_REMOTE:-ssh://git@git.ts.vpn.lmgx.site:2222/gradrix/home-lab.git}
VAULT=${GFLO_VAULT_PASS:-$HOME/repos/home-lab/ansible/.vault_pass.txt}
CORE=${GFLO_ROUTE_CORE:-https://git.ts.vpn.lmgx.site/api/healthz https://grafana.ts.vpn.lmgx.site/api/health https://prometheus.ts.vpn.lmgx.site/-/ready}
WAIT_S=${GFLO_ROUTE_WAIT_S:-180}
ANSIBLE=${GFLO_ANSIBLE:-ansible-playbook}
DOMAIN=ts.vpn.lmgx.site
RIG_IP=100.64.0.5
FILE=ansible/group_vars/all/factory_services.yml
RESERVED=" git grafana prometheus homeassistant zigbee2mqtt immich coach remoteterm lights floorsucker node-1 node-2 acer leds azure-vm monster-gaming-pc ntfy api www headscale "
log() { echo "$(date -Is) route: $*" >&2; }

if [ "${1:-}" = remove ] && [ $# -eq 2 ]; then set -- remove "$2" 18100 /; elif ! { [ "${1:-}" = add ] && [ $# -eq 5 ]; }; then
  echo "usage: route.sh add NAME PORT HEALTH SMOKE_JSON | route.sh remove NAME" >&2; exit 64
fi
action=$1 name=$2 port=$3 health=$4
smoke=${5:-null}
if [ "$action" = add ]; then
  jq -e 'type == "object" and (.path | type == "string" and test("^/[A-Za-z0-9._~/-]{0,100}$")) and
    (.status | type == "number" and floor == . and . >= 200 and . < 300) and
    (.contains | type == "string" and length > 0 and length <= 200)' <<<"$smoke" >/dev/null ||
    { log 'a valid smoke operation contract is required'; exit 64; }
fi
[[ $name =~ ^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$ ]] && [[ $RESERVED != *" $name "* ]] || { log "name $name refused"; exit 64; }
[[ $port =~ ^[0-9]{4,5}$ ]] && [ "$port" -ge 1024 ] && [ "$port" -le 65535 ] || { log "port $port refused"; exit 64; }
[[ $health =~ ^/[A-Za-z0-9._~/-]{0,100}$ ]] || { log "health path refused"; exit 64; }
line="  - { name: $name, host: monster-gaming-pc, upstream: \"$RIG_IP:$port\", probe: $health }"

answers() {  # URL: readiness requires HTTP 200 (the first request waits for DNS and its certificate)
  local end=$(( $(date +%s) + WAIT_S )) code
  while :; do
    code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' "$1" || true)
    [ "$code" = 200 ] && return 0
    [ "$(date +%s)" -ge "$end" ] && { log "$1 answered ${code:-nothing}"; return 1; }
    sleep 5
  done
}
core_ok() { local url; for url in $CORE; do answers "$url" || return 1; done; }
operation_ok() {
  local path expected contains page code
  path=$(jq -r .path <<<"$smoke"); expected=$(jq -r .status <<<"$smoke"); contains=$(jq -r .contains <<<"$smoke")
  # the page is read whole up to 8 MiB (2026-12-13: a 64 KiB cap refused control-plane's 123 KB /services, a healthy release)
  # each refusal says why (2026-12-14: control-plane's /services took over 15 s and the factory's next attempt saw only
  # "verification failed"); the issue loop hands the last line to the next attempt
  page=$(mktemp); code=$(curl -s -m 15 --max-filesize 8388608 -o "$page" -w '%{http_code} %{time_total}' "https://$name.$DOMAIN$path") \
    || { log "operation check: $path gave no complete answer within 15 s (${code:-none})"; rm -f "$page"; return 1; }
  [ "${code%% *}" = "$expected" ] || { log "operation check: $path answered ${code%% *}, expected $expected"; rm -f "$page"; return 1; }
  jq -eRs --arg text "$contains" 'contains($text)' < "$page" >/dev/null \
    || { log "operation check: $path answered without \"$contains\""; rm -f "$page"; return 1; }
  rm -f "$page"; log "operation check: $path answered $expected in ${code#* } s"; return 0
}
apply() { (cd "$CLONE/ansible" && timeout 1800 $ANSIBLE site.yml --tags headscale --limit node-1 --vault-password-file "$VAULT") >&2; }

exec 8>"${XDG_RUNTIME_DIR:-/tmp}/gflo-route.lock"; flock 8
if [ ! -d "$CLONE/.git" ]; then mkdir -p "$(dirname "$CLONE")"; git clone -q "$REMOTE" "$CLONE"; fi
git -C "$CLONE" fetch -q origin main && git -C "$CLONE" reset -q --hard origin/main
if [ "$action" = remove ]; then
  grep -q "^  - { name: $name," "$CLONE/$FILE" || { log "$name is not routed"; exit 0; }
  core_ok || { log "the lab does not answer before the change: not touching it"; exit 1; }
  grep -v "^  - { name: $name," "$CLONE/$FILE" > "$CLONE/$FILE.new"
  grep -q "^  - { name:" "$CLONE/$FILE.new" || echo "  []" >> "$CLONE/$FILE.new"
  mv "$CLONE/$FILE.new" "$CLONE/$FILE"
  git -C "$CLONE" -c user.name=gflo-route -c user.email=factory@gflo.local commit -qam "Unroute factory service $name (gflo route.sh)"
  git -C "$CLONE" push -q origin HEAD:main
  if apply && core_ok; then log "$name unrouted"; exit 0; fi
  git -C "$CLONE" -c user.name=gflo-route -c user.email=factory@gflo.local revert --no-edit HEAD >/dev/null
  git -C "$CLONE" push -q origin HEAD:main || log "could not push the revert"
  apply || true
  core_ok && exit 1
  log "the lab does not answer after the revert"; exit 2
fi
committed=0
if grep -qxF "$line" "$CLONE/$FILE"; then
  answers "https://$name.$DOMAIN$health" && operation_ok && { log "$name already routed and operation verified"; exit 0; }
  log "$name is listed but does not answer: applying again"
else
  core_ok || { log "the lab does not answer before the change: not touching it"; exit 1; }
  { grep -v -e '^  \[\]$' -e "^  - { name: $name," "$CLONE/$FILE"; echo "$line"; } > "$CLONE/$FILE.new" && mv "$CLONE/$FILE.new" "$CLONE/$FILE"
  git -C "$CLONE" -c user.name=gflo-route -c user.email=factory@gflo.local commit -qam "Route factory service $name: https://$name.$DOMAIN -> rig :$port (gflo route.sh)"
  git -C "$CLONE" push -q origin HEAD:main
  committed=1
fi
if apply && answers "https://$name.$DOMAIN$health" && operation_ok && core_ok; then log "$name routed and operation verified"; exit 0; fi
log "$name failed"
if [ "$committed" = 1 ]; then  # only the commit this run made is undone
  git -C "$CLONE" -c user.name=gflo-route -c user.email=factory@gflo.local revert --no-edit HEAD >/dev/null
  git -C "$CLONE" push -q origin HEAD:main || log "could not push the revert"
fi
apply || true
core_ok && exit 1
log "the lab does not answer after the revert"; exit 2
