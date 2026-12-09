#!/bin/sh
# Research zone on the rig (unit 08): zone.sh up|down|guard|rotate. The SearXNG secret is made once and kept in the state dir.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
state=$HOME/.local/state/gflo-zones
mkdir -p "$state"
[ -s "$state/searxng-secret" ] || (umask 077; openssl rand -hex 32 > "$state/searxng-secret")
SEARXNG_SECRET=$(cat "$state/searxng-secret"); export SEARXNG_SECRET
compose() { docker compose -p gflo-zones -f "$here/compose.yml" "$@"; }
case "${1:-}" in
  up) docker build -q -t gflo-webtool -f "$here/images/webtool.Dockerfile" "$here" >/dev/null; compose up -d --force-recreate ;;
  down) compose down ;;
  rotate) docker exec gflo-egress squid -k rotate ;;
  guard) exec python3 "$here/guard.py" ;;
  *) echo "usage: zone.sh up|down|guard|rotate" >&2; exit 2 ;;
esac
