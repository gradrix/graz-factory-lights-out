#!/usr/bin/env bash
# Controller-side timer. The rig never receives notification credentials.
set -euo pipefail
state=${XDG_STATE_HOME:-$HOME/.local/state}/gflo-gpu-monitor
mkdir -p "$state"
now=$(date +%s)
if ! alarm=$(timeout 20 ssh -o BatchMode=yes -o ConnectTimeout=5 "${GFLO_RIG:-monster-gaming-pc.lan}" \
  'python3 ~/.local/bin/gpu-watch'); then
  alarm='GPU scheduler monitor unreachable'
fi
if [[ -z "$alarm" ]]; then
  rm -f "$state/pending" "$state/notified"
  exit 0
fi
echo "$alarm" >&2
if [[ "$alarm" != Runnable* ]]; then
  [[ -f "$state/pending" ]] || echo "$now" > "$state/pending"
  (( now - $(cat "$state/pending") >= 300 )) || exit 0
else
  rm -f "$state/pending"
fi
[[ "$alarm" != "$(cat "$state/notified" 2>/dev/null || true)" ]] || exit 0
token=$(cat "${GFLO_NTFY_TOKEN_FILE:-$HOME/.config/gflo/ntfy-token}")
curl -fsS --max-time 10 -H "Authorization: Bearer $token" -H 'Title: GPU scheduler' -H 'Tags: warning' \
  -H "Click: ${GFLO_GPU_URL:-https://factory.ts.vpn.lmgx.site/gpu}" --data-binary "$alarm" \
  "${GFLO_NTFY_URL:-https://ntfy.lmgx.site}/${GFLO_NTFY_TOPIC:-homelab-alerts}" >/dev/null
echo "$alarm" > "$state/notified"
