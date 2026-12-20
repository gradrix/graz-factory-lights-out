#!/usr/bin/env bash
# Run as the rig account. The host enables loginctl linger once at provisioning.
set -euo pipefail
case $1 in
  gflo-flow) entry=gflo-flow/current/ops/factory/flow.py ;;
  gflo-skills) entry=skills-lab/view/ops/skilllab/view.py ;;
  *) exit 64 ;;
esac
[[ $2 =~ ^[0-9.]+$ && $3 =~ ^[0-9]+$ && -f $HOME/$entry ]]
unit=$1.service
dir=$HOME/.config/systemd/user
mkdir -p "$dir"
cat >"$dir/$unit.new" <<UNIT
[Unit]
Description=GFLO $1 mesh view
StartLimitIntervalSec=0
[Service]
WorkingDirectory=%h
ExecStart=/usr/bin/python3 %h/$entry serve --bind $2 --port $3
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
UNIT
# Release a transient unit's name before loading the permanent one.
systemctl --user stop "$unit" 2>/dev/null || true
systemctl --user reset-failed "$unit" 2>/dev/null || true
mv "$dir/$unit.new" "$dir/$unit"
systemctl --user daemon-reload
systemctl --user enable --now "$unit"
for i in {1..20}; do
    if curl --max-time 2 -fs "http://$2:$3/health" >/dev/null; then
        if lines=$(crontab -l 2>/dev/null) && grep -q "^@reboot sleep 60 .*# $1$" <<<"$lines"; then
            sed "/^@reboot sleep 60 .*# $1$/d" <<<"$lines" | crontab -
        fi
        systemctl --user is-enabled "$unit"
        exit 0
    fi
    sleep 1
done
exit 1
