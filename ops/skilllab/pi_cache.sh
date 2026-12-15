#!/usr/bin/env bash
# Prepare Pi once for every skills lab trial (pi_agent.CachedPi mounts it read-only at /opt/skilllab-pi).
#   ops/skilllab/pi_cache.sh [VERSION]      default 1.10.0 -> ~/skills-lab/agent-cache/pi-VERSION
# It runs Harbor's own install snippet (nvm, Node major, `npm install -g` of the pinned Pi) in a throwaway Debian
# container with HOME=/opt/skilllab-pi, the path trials see, so nvm's files and links are right there. Runs as the
# rig user (files owned by them, mounted read-only). Rebuild when Harbor's snippet or the Pi pin changes.
set -euo pipefail
ver=${1:-1.10.0}
dest=$HOME/skills-lab/agent-cache/pi-$ver
py=$HOME/.local/share/uv/tools/harbor/bin/python
snippet=$("$py" -c 'from harbor.agents.installed.node_install import nvm_node_install_snippet as s; print(s())')
pkg=$("$py" -c 'from harbor.agents.installed import pi; print(pi._CURRENT_PI_PACKAGE)')
rm -rf "$dest.tmp"; mkdir -p "$dest.tmp"
docker run --rm -e HOME=/opt/skilllab-pi -v "$dest.tmp:/opt/skilllab-pi" debian:bookworm-slim bash -c "
  set -euo pipefail; apt-get update -qq >/dev/null && apt-get install -y -qq curl ca-certificates >/dev/null
  $snippet && npm install -g --ignore-scripts $pkg@$ver && npm cache clean --force >/dev/null 2>&1
  rm -rf \$HOME/.npm \$HOME/.cache; pi --version | tail -n 1 > \$HOME/VERSION
  chown -R $(id -u):$(id -g) \$HOME"
[ "$(cat "$dest.tmp/VERSION")" = "$ver" ] || { echo "built Pi $(cat "$dest.tmp/VERSION"), wanted $ver" >&2; exit 1; }
chmod -R a+rX "$dest.tmp"
rm -rf "$dest" && mv "$dest.tmp" "$dest"
echo "Pi $ver prepared in $dest ($(du -sh "$dest" | cut -f1))"
