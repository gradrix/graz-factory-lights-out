#!/usr/bin/env bash
# Install gpu-lease (ops/gpu/lease.py, unit 28) on the rig at a stable path, not inside a queue job's code snapshot:
# ~/gflo-gpu/<sha>/ops/gpu/lease.py, linked as ~/.local/bin/gpu-lease. Committed code only. The state file format is
# unchanged across versions, so installing while a lease is held is safe; the old copy stays for running processes.
#   ops/gpu/install.sh        Environment: GFLO_RIG (default monster-gaming-pc.lan)
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive HEAD ops/gpu/lease.py | ssh -o BatchMode=yes "$RIG" \
  "mkdir -p ~/gflo-gpu/$sha ~/.local/bin && tar -x -C ~/gflo-gpu/$sha && chmod +x ~/gflo-gpu/$sha/ops/gpu/lease.py &&
   ln -sfn ~/gflo-gpu/$sha/ops/gpu/lease.py ~/.local/bin/gpu-lease && ~/.local/bin/gpu-lease status >/dev/null &&
   echo \"gpu-lease $sha installed\""
