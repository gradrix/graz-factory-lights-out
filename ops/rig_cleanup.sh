#!/usr/bin/env bash
# Daily cleanup of what the factory leaves on the rig (2026-12-15: the disk reached 87%). Removes only the factory's own
# leftovers: deploy images of factory services beyond the live one and the newest KEEP_IMAGES, untagged images, and the
# clones and sandboxes of factory runs older than KEEP_DAYS (their status, record, logs and patches stay). Never touches
# models, named volumes, the image service's images or anything a container uses. Prints what it freed.
# Install (crontab, no daemon-reload on the rig): ops/rig_cleanup.sh --install
set -euo pipefail
CHANGES=${GFLO_CHANGES:-$HOME/factory/changes}
KEEP_IMAGES=${GFLO_KEEP_IMAGES:-3}
KEEP_DAYS=${GFLO_KEEP_DAYS:-14}
DOCKER=${DOCKER:-docker}
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" = --install ]; then
  mkdir -p "$HOME/.local/bin" "$HOME/.local/state/gflo-cleanup"
  cp "$HERE/rig_cleanup.sh" "$HOME/.local/bin/gflo-cleanup"
  chmod 755 "$HOME/.local/bin/gflo-cleanup"
  { crontab -l 2>/dev/null | grep -v 'gflo-cleanup' || true
    echo "17 4 * * * \$HOME/.local/bin/gflo-cleanup >> \$HOME/.local/state/gflo-cleanup/log 2>&1 # gflo-cleanup"; } | crontab -
  echo "installed: daily 04:17, log ~/.local/state/gflo-cleanup/log"
  exit 0
fi

before=$(df -BM --output=avail "$HOME" | tail -1 | tr -dc 0-9)
echo "$(date -Is) cleanup, ${before} MB free"

# deploy images of factory services (gflo-svc-NAME:RELEASE, ops/apps/serve.py): keep what a container uses (the live one,
# a rollback in progress) and the newest KEEP_IMAGES per service, so a rollback still has its previous release
used=$($DOCKER ps -a --format '{{.Image}}')
$DOCKER images --format '{{.Repository}} {{.Tag}} {{.CreatedAt}}' | awk '$1 ~ /^gflo-svc-/ && $2 != "<none>"' |
  sort -k1,1 -k3,4r | awk -v keep="$KEEP_IMAGES" '{n[$1]++; if (n[$1] > keep) print $1 ":" $2}' |
  while read -r image; do
    grep -qxF "$image" <<<"$used" && continue
    $DOCKER rmi "$image" >/dev/null && echo "removed image $image"
  done

$DOCKER image prune -f >/dev/null && echo "pruned untagged images"

# factory runs older than KEEP_DAYS: the clones and sandboxes go, the record stays (status.json, request.log,
# engine/record.json, events, reports, patches)
if [ -d "$CHANGES" ]; then
  find "$CHANGES" -mindepth 2 -maxdepth 2 -type d -mtime +"$KEEP_DAYS" | while read -r run; do
    [ -f "$run/pid" ] && kill -0 "$(cat "$run/pid")" 2>/dev/null && continue  # still running
    for d in "$run/repo" "$run"/engine/queue*/integration "$run"/state/*/workspace "$run"/state/*/attempts/*/workspace; do
      [ -d "$d" ] && rm -rf "$d" && echo "removed $d"
    done
  done
fi

after=$(df -BM --output=avail "$HOME" | tail -1 | tr -dc 0-9)
echo "$(date -Is) done, $((after - before)) MB freed, ${after} MB free"
