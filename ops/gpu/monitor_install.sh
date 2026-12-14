#!/usr/bin/env bash
# After install.sh, run on the controller. Pin the monitor to the same committed revision.
set -euo pipefail
cd "$(dirname "$0")/../.."
units=$HOME/.config/systemd/user
mkdir -p "$units" "$HOME/.local/bin"
git show HEAD:ops/gpu/monitor.sh > "$HOME/.local/bin/gflo-gpu-monitor"
cat > "$units/gflo-gpu-monitor.service" <<'UNIT'
[Unit]
Description=Sample GPU scheduler health and report sustained stalls
[Service]
Type=oneshot
EnvironmentFile=-%h/.config/gflo/gpu-monitor.env
ExecStart=/bin/bash %h/.local/bin/gflo-gpu-monitor
TimeoutStartSec=40
UNIT
cat > "$units/gflo-gpu-monitor.timer" <<'UNIT'
[Unit]
Description=Observe GPU scheduler every 30 seconds
[Timer]
OnStartupSec=10
OnUnitActiveSec=30
AccuracySec=1
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now gflo-gpu-monitor.timer
systemctl --user start gflo-gpu-monitor.service
