#!/usr/bin/env bash
# Derive the skills lab's run suite from skill2env-lite (unit 31): the same tasks with every phase on the public network.
#   ops/skilllab/suite_net.sh [SRC] [DEST]     default ~/skills-lab/suites/skill2env-lite -> skill2env-lite-net
# Why: the rig's WSL kernel has no CONFIG_NFT_FIB_INET, so Harbor's egress sidecar (no-network / allowlist with the
# model relay allowed) cannot run there; the owner's direction is plain trials "with tools and the internet" anyway, and
# every arm gets the same network, so paired comparisons stay fair. Files are hard links; only task.toml is rewritten
# (a new file, never through a link), so the source suite is never changed.
set -euo pipefail
src=${1:-$HOME/skills-lab/suites/skill2env-lite}
dest=${2:-$HOME/skills-lab/suites/skill2env-lite-net}
[ -d "$src" ] || { echo "no suite at $src" >&2; exit 1; }
rm -rf "$dest.tmp"
cp -al "$src" "$dest.tmp"
find "$dest.tmp" -name task.toml | while read -r toml; do
  sed -E 's/^network_mode = "(no-network|allowlist)"$/network_mode = "public"/' "$toml" > "$toml.new"
  mv -f "$toml.new" "$toml"
done
# Scripts lost their executable bit in the published suite (all files dated 1970, mode 0644: 8613 files with a #! line,
# 2026-12-15). Most checks start them with bash or python, but buddy-sings's checker runs tests/probe_designer.py
# itself ("Permission denied"), so half its score was out of reach even for the reference solution. Give every #! file
# its bit back, on a copy (never through the hard link into the source suite).
find "$dest.tmp" -type f ! -perm -u+x | while read -r f; do
  [ "$(head -c 2 "$f" | tr -d '\0')" = '#!' ] || continue
  cp -p "$f" "$f.x" && chmod +x "$f.x" && mv -f "$f.x" "$f"
done
rm -rf "$dest" && mv "$dest.tmp" "$dest"
echo "$(find "$dest" -name task.toml | wc -l) tasks in $dest; network: $(grep -rh '^network_mode' "$dest" --include=task.toml | sort | uniq -c | tr '\n' ' ')"
