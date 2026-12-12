#!/usr/bin/env bash
# Owner-managed runtime egress. Never invoke from generated app/model code.
# Runtime containers join only $GFLO_RUNTIME_ZONE, with HTTP(S)_PROXY pointing
# at http://$GFLO_RUNTIME_ZONE-proxy:3128 and NO_PROXY empty.
set -euo pipefail
zone=${GFLO_RUNTIME_ZONE:-gflo-control-runtime}
[[ $zone =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$ ]] || { echo 'invalid runtime zone' >&2; exit 2; }
state=${GFLO_RUNTIME_ZONE_STATE:-$HOME/.local/state/gflo-runtime-zones/$zone}
proxy=$zone-proxy
outbound=$zone-out
label=gflo.runtime-zone
image=ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029
owned_network() {
  [ "$(docker network inspect -f '{{index .Labels "gflo.runtime-zone"}}' "$1")" = "$zone" ] || {
    echo 'refusing foreign runtime network' >&2; exit 2;
  }
}
case ${1:-} in
  config)
    # Config is deliberately generated without reading any credential material.
    cat <<'CONF'
http_port 3128
acl CONNECT method CONNECT
acl secure port 443
acl plain port 9090
acl tls_services dstdomain -n git.ts.vpn.lmgx.site prometheus.ts.vpn.lmgx.site
acl prometheus_direct dstdomain -n node-1.ts.vpn.lmgx.site
http_access allow CONNECT secure tls_services
http_access deny CONNECT
http_access allow plain prometheus_direct
http_access deny all
cache deny all
access_log none
cache_log /dev/null
cache_store_log none
pid_filename /tmp/squid.pid
coredump_dir /tmp
forwarded_for delete
via off
CONF
    ;;
  up)
    umask 077
    mkdir -p "$state"
    chmod 700 "$state"
    "$0" config > "$state/squid.conf"
    for net in "$zone" "$outbound"; do
      if docker network inspect "$net" >/dev/null 2>&1; then
        owned_network "$net"
      elif [ "$net" = "$zone" ]; then
        docker network create --label "$label=$zone" --internal \
          -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$net" >/dev/null
      else
        docker network create --label "$label=$zone" "$net" >/dev/null
      fi
    done
    [ "$(docker network inspect -f '{{.Internal}} {{index .Options "com.docker.network.bridge.gateway_mode_ipv4"}}' "$zone")" = 'true isolated' ] || {
      echo 'runtime network is not isolated' >&2; exit 2;
    }
    if docker container inspect "$proxy" >/dev/null 2>&1; then
      [ "$(docker inspect -f '{{index .Config.Labels "gflo.runtime-zone"}}' "$proxy")" = "$zone" ] || {
        echo 'refusing foreign runtime proxy' >&2; exit 2;
      }
      docker rm -f "$proxy" >/dev/null
    fi
    docker run -d --pull never --name "$proxy" --label "$label=$zone" \
      --restart unless-stopped --network "$outbound" --ulimit nofile=65536 \
      --memory 256m --cpus 1 --pids-limit 128 --log-driver none \
      --security-opt no-new-privileges \
      -v "$state/squid.conf:/etc/squid/squid.conf:ro" "$image" >/dev/null
    docker network connect "$zone" "$proxy"
    ;;
  down)
    if docker container inspect "$proxy" >/dev/null 2>&1; then
      [ "$(docker inspect -f '{{index .Config.Labels "gflo.runtime-zone"}}' "$proxy")" = "$zone" ] || exit 2
      docker rm -f "$proxy" >/dev/null
    fi
    for net in "$zone" "$outbound"; do
      if docker network inspect "$net" >/dev/null 2>&1; then
        owned_network "$net"
        docker network rm "$net" >/dev/null
      fi
    done
    ;;
  *) echo 'usage: runtime_zone.sh config|up|down' >&2; exit 2 ;;
esac
