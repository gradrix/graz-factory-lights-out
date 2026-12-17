#!/usr/bin/env bash
# Install the factory flow view (ops/factory/flow.py) on the rig from the committed tree, mesh address only:
#   ops/factory/flow_install.sh          snapshot ~/gflo-flow/<sha>, (re)start the transient user unit gflo-flow
# A transient unit (systemd-run) needs no daemon-reload on the rig, which running builds must not see; a crontab
# @reboot line starts it again after the rig restarts. https://factory.ts.vpn.lmgx.site is its route
# (ops/controller/route.sh add factory 18210 /health ...). Environment: GFLO_RIG (default monster-gaming-pc.lan),
# GFLO_FLOW_BIND (default 100.64.0.5, the rig's mesh address), GFLO_FLOW_PORT (default 18210).
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
BIND=${GFLO_FLOW_BIND:-100.64.0.5}
PORT=${GFLO_FLOW_PORT:-18210}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive HEAD ops/skilllab/projection.py ops/factory/flow.py ops/factory/submissions.py ops/factory/control.{html,js} ops/factory/factory.css | ssh -o BatchMode=yes "$RIG" \
  "rm -rf ~/gflo-flow/$sha && mkdir -p ~/gflo-flow/$sha && tar -x -C ~/gflo-flow/$sha && ln -sfn ~/gflo-flow/$sha ~/gflo-flow/current"
start="systemd-run --user --unit gflo-flow --property=Restart=always --property=RestartSec=5 /usr/bin/python3 \$HOME/gflo-flow/current/ops/factory/flow.py serve --bind $BIND --port $PORT"
ssh -o BatchMode=yes "$RIG" "systemctl --user stop gflo-flow 2>/dev/null; systemctl --user reset-failed gflo-flow 2>/dev/null; $start >/dev/null &&
  { crontab -l 2>/dev/null | grep -v 'gflo-flow' || true; echo \"@reboot sleep 60 && $start # gflo-flow\"; } | crontab - &&
  for i in \$(seq 20); do curl -sf http://$BIND:$PORT/health >/dev/null && echo 'gflo-flow up at http://$BIND:$PORT/' && exit 0; sleep 1; done; echo 'gflo-flow did not answer' >&2; exit 1"
