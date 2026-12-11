#!/usr/bin/env bash
# Install the image service on the rig from the committed tree (unit 28d): snapshot under ~/gflo-image-src/<sha>, then
#   ops/image/install.sh [build|fetch|up|...]     runs `launch.py ACTION` there (default: build)
# Environment: GFLO_RIG (default monster-gaming-pc.lan)
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive HEAD ops/image ops/gpu/lease.py ops/gpu/router_unload.py | ssh -o BatchMode=yes "$RIG" \
  "rm -rf ~/gflo-image-src/$sha && mkdir -p ~/gflo-image-src/$sha && tar -x -C ~/gflo-image-src/$sha"
ssh -o BatchMode=yes "$RIG" "cd ~/gflo-image-src/$sha && python3 ops/image/launch.py ${1:-build}"
