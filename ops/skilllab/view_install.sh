#!/usr/bin/env bash
# Install the skills lab view (ops/skilllab/view.py, unit 31) on the rig from the committed tree, mesh address only:
#   ops/skilllab/view_install.sh        snapshot ~/skills-lab/view-<sha>, (re)start the transient user unit gflo-skills
# Same pattern as ops/factory/flow_install.sh (no daemon-reload on the rig; a crontab @reboot line restarts it).
# https://skills.ts.vpn.lmgx.site is its route (ops/controller/route.sh add skills 18220 /health ...).
# Environment: GFLO_RIG (default monster-gaming-pc.lan), GFLO_SKILLS_BIND (default 100.64.0.5), GFLO_SKILLS_PORT (18220).
set -euo pipefail
RIG=${GFLO_RIG:-monster-gaming-pc.lan}
BIND=${GFLO_SKILLS_BIND:-100.64.0.5}
PORT=${GFLO_SKILLS_PORT:-18220}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
sha=$(git -C "$REPO" rev-parse --short HEAD)
git -C "$REPO" archive HEAD gflo/__init__.py gflo/cpu_pool.py ops/skilllab ops/skills ops/models/registry.json ops/factory/experience.py | ssh -o BatchMode=yes "$RIG" \
  "rm -rf ~/skills-lab/view-$sha && mkdir -p ~/skills-lab/view-$sha && tar -x -C ~/skills-lab/view-$sha && ln -sfn ~/skills-lab/view-$sha ~/skills-lab/view"
start="systemd-run --user --unit gflo-skills --property=Restart=always --property=RestartSec=5 /usr/bin/python3 \$HOME/skills-lab/view/ops/skilllab/view.py serve --bind $BIND --port $PORT"
ssh -o BatchMode=yes "$RIG" "systemctl --user stop gflo-skills 2>/dev/null; systemctl --user reset-failed gflo-skills 2>/dev/null; $start >/dev/null &&
  { crontab -l 2>/dev/null | grep -v 'gflo-skills' || true; echo \"@reboot sleep 60 && $start # gflo-skills\"; } | crontab - &&
  for i in \$(seq 20); do curl -sf http://$BIND:$PORT/health >/dev/null && echo 'gflo-skills up at http://$BIND:$PORT/' && exit 0; sleep 1; done; echo 'gflo-skills did not answer' >&2; exit 1"
