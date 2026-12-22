#!/usr/bin/env bash
# Install a pinned local-only worker and a low-priority user timer, independent of legacy queues.
set -euo pipefail
rig=${GFLO_RIG:-monster-gaming-pc.lan}
cd "$(dirname "$0")/../.."
sha=$(git rev-parse HEAD)
git archive HEAD gflo ops | ssh "$rig" "set -e; umask 077; dest=\$HOME/.local/share/gflo-continuous/$sha; mkdir -p \$dest; tar xf - -C \$dest"
ssh "$rig" bash -s -- "$sha" <<'REMOTE'
set -euo pipefail
umask 077
root=$HOME/.local/state/gflo-continuous
units=$HOME/.config/systemd/user
dest=$HOME/.local/share/gflo-continuous/$1
mkdir -p "$root" "$units"
cd "$dest"
image=$(docker image inspect python:3.12-slim --format '{{.Id}}')
command -v gpu-lease >/dev/null
test -s "$HOME/.local/state/gflo-router/api-key"
python3 -B -c 'from ops.factory.continuous import Checks,CASES; import sys; [Checks(sys.argv[1],case,0) for case in CASES]' "$image"
printf '{"code":"%s","image":"%s","model":"qwen4-35b"}\n' "$1" "$image" >identity.json
if [ -e "$root/pending.json" ]; then
  jq -e --slurpfile id identity.json '.identity==$id[0]' "$root/pending.json" >/dev/null
fi
cat >"$units/gflo-continuous.service" <<EOF
[Unit]
Description=Local Factory and skill comparison pair
[Service]
Type=oneshot
WorkingDirectory=$dest
Environment=PATH=/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -B -m ops.factory.continuous
TimeoutStartSec=12min
TimeoutStopSec=30
Nice=10
UMask=0077
SuccessExitStatus=75
EOF
cat >"$units/gflo-continuous.timer" <<'EOF'
[Unit]
Description=Alternate local coding and skill trials
[Timer]
OnActiveSec=15s
OnUnitInactiveSec=10min
AccuracySec=15s
[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now gflo-continuous.timer
systemctl --user is-active gflo-continuous.timer
REMOTE
