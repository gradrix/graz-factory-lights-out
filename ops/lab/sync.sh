#!/bin/bash
# Guard ladder L2 (unit 09): publish the mirror's gflo/* branches to UPSTREAM.
#   sync.sh MIRROR_DIR UPSTREAM_URL
# Trusts nothing in the mirror beyond its objects and gflo/* refs: the upstream URL is an argument (the mirror's
# own remote config is ignored), hooks are disabled for every git command here, and the refspec names only
# refs/heads/gflo/*. A branch that changes files which run code by themselves is refused: CI workflows (.github/,
# .gitlab-ci*) and git hooks (.githooks/; home-lab sets core.hooksPath to it, so a hook on a checked-out branch
# would run on the user's machine). Refused branches are listed and not pushed; exit 1 if any.
set -euo pipefail
mirror=$1; upstream=$2
g() { git -c core.hooksPath=/dev/null -c protocol.file.allow=always --git-dir "$mirror" "$@"; }
g fetch -q --no-tags "$upstream" '+refs/heads/main:refs/upstream/main'
refused=0; push=()
while read -r ref; do
  [ -n "$ref" ] || continue
  bad=$(g diff --name-only --no-renames refs/upstream/main..."$ref" | grep -E '^(\.github/|\.gitlab-ci|\.githooks/)' || true)
  if [ -n "$bad" ]; then echo "refused ${ref#refs/heads/}: changes $(echo $bad)" >&2; refused=1
  else push+=("+$ref:$ref"); fi
done < <(g for-each-ref --format='%(refname)' 'refs/heads/gflo/')
[ ${#push[@]} -eq 0 ] || g push -q "$upstream" "${push[@]}"
exit $refused
