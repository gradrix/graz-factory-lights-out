#!/usr/bin/env bash
# Run the controller (issue loop, pathguard) from a deploy checkout that only ever holds pushed commits (unit 30):
#   ops/controller/install_live.sh
# Clones Forgejo gflo main to ~/gflo-live once, refuses a checkout with local changes or off main, installs the units
# from ops/controller/systemd (gflo-issues fast-forwards the checkout before each round) and restarts the timers.
# Environment: GFLO_LIVE (default ~/gflo-live), GFLO_LIVE_REMOTE (Forgejo gflo), SYSTEMD_USER_DIR.
set -euo pipefail
live=${GFLO_LIVE:-$HOME/gflo-live}
remote=${GFLO_LIVE_REMOTE:-ssh://git@git.ts.vpn.lmgx.site:2222/gradrix/gflo.git}
units=${SYSTEMD_USER_DIR:-$HOME/.config/systemd/user}
here=$(cd "$(dirname "$0")" && pwd)
[ -d "$live/.git" ] || git clone -q --branch main "$remote" "$live"
[ "$(git -C "$live" rev-parse --abbrev-ref HEAD)" = main ] || { echo "$live is not on main" >&2; exit 1; }
[ -z "$(git -C "$live" status --porcelain)" ] || { echo "$live has local changes; it must only hold pushed commits" >&2; exit 1; }
git -C "$live" pull --ff-only -q
mkdir -p "$units"
for unit in gflo-issues.service gflo-issues.timer gflo-pathguard.service gflo-pathguard.timer gflo-skills.service gflo-skills.timer; do
  install -m 644 "$here/systemd/$unit" "$units/$unit"
done
systemctl --user daemon-reload
systemctl --user enable -q --now gflo-issues.timer gflo-pathguard.timer gflo-skills.timer
echo "controller runs from $live at $(git -C "$live" rev-parse --short HEAD)"
