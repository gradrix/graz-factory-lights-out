#!/usr/bin/env bash
# Install the factory flow view (ops/factory/flow.py) on the rig from the committed tree, mesh address only:
#   ops/factory/flow_install.sh          snapshot ~/gflo-flow/<sha>, (re)start the persistent user unit gflo-flow
# https://factory.ts.vpn.lmgx.site is its route
# (ops/controller/route.sh add factory 18210 /health ...). Environment: GFLO_RIG (default monster-gaming-pc.lan),
# GFLO_FLOW_BIND (default 100.64.0.5, the rig's mesh address), GFLO_FLOW_PORT (default 18210).
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
BIND=${GFLO_FLOW_BIND:-100.64.0.5}
PORT=${GFLO_FLOW_PORT:-18210}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive HEAD ops/skilllab/projection.py ops/factory/flow.py ops/factory/submissions.py ops/factory/control.{html,js} ops/factory/research.{html,js} ops/factory/factory.css | ssh -o BatchMode=yes "$RIG" \
  "rm -rf ~/gflo-flow/$sha && mkdir -p ~/gflo-flow/$sha && tar -x -C ~/gflo-flow/$sha && ln -sfn ~/gflo-flow/$sha ~/gflo-flow/current"
ssh -o BatchMode=yes "$RIG" "bash -s -- gflo-flow $BIND $PORT" <"$REPO/ops/controller/view_unit.sh"
