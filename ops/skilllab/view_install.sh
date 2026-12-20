#!/usr/bin/env bash
# Install the skills lab view (ops/skilllab/view.py, unit 31) on the rig from the committed tree, mesh address only:
#   ops/skilllab/view_install.sh        snapshot ~/skills-lab/view-<sha>, (re)start the persistent user unit gflo-skills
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
ssh -o BatchMode=yes "$RIG" "bash -s -- gflo-skills $BIND $PORT" <"$REPO/ops/controller/view_unit.sh"
