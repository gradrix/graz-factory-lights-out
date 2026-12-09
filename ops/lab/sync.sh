#!/bin/sh
# Guard ladder L2 (unit 09): publish the mirror's gflo/* branches upstream. The refspec names only refs/heads/gflo/*,
# so main or any other ref is never pushed, even if something put one in the mirror past its hook.
#   sync.sh MIRROR_DIR
set -eu
git --git-dir "$1" push -q --force upstream 'refs/heads/gflo/*:refs/heads/gflo/*'
