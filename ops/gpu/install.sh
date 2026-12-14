#!/usr/bin/env bash
# Install gpu-lease (ops/gpu/lease.py, unit 28) on the rig at a stable path, not inside a queue job's code snapshot:
# ~/gflo-gpu/<sha>/ops/gpu/lease.py, linked as ~/.local/bin/gpu-lease. Committed code only. Since 2026-12-12 times count
# from boot; this copy converts the wall-clock times of older running copies (process-held leases go on safely), but an
# older copy holding a ttl lease (the image service's container) would read boot times as expired: install only while no
# ttl lease is held or awaited (GPU_LEASE_INSTALL_BUSY=1 overrides), then rebuild the image service at once.
#   ops/gpu/install.sh        Environment: GFLO_RIG (default monster-gaming-pc.lan)
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
if [ "${GPU_LEASE_INSTALL_BUSY:-0}" != 1 ] && ssh -o BatchMode=yes "$RIG" '[ -x ~/.local/bin/gpu-lease ] && ~/.local/bin/gpu-lease status' |
    jq -e '[.holder, .waiting[]?] | map(select(. != null and .ttl)) | length > 0' >/dev/null; then
  echo "a ttl lease (the image service) is held or awaited: install when no image is being made" >&2; exit 75
fi
git -C "$REPO" archive HEAD ops/gpu/lease.py ops/gpu/watch.py | ssh -o BatchMode=yes "$RIG" \
  "mkdir -p ~/gflo-gpu/$sha ~/.local/bin && tar -x -C ~/gflo-gpu/$sha && chmod +x ~/gflo-gpu/$sha/ops/gpu/lease.py &&
   ln -sfn ~/gflo-gpu/$sha/ops/gpu/watch.py ~/.local/bin/gpu-watch &&
   ln -sfn ~/gflo-gpu/$sha/ops/gpu/lease.py ~/.local/bin/gpu-lease && ~/.local/bin/gpu-lease status >/dev/null &&
   echo \"gpu-lease $sha installed\""
