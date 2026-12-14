#!/usr/bin/env bash
# Calibrate every build task's verifier (Docker, no model): the reference N times (default 5), the empty starter, and
# every partial or cheating variant under TASK/calib/. One line per check; exit 1 when any expectation fails.
#   calibrate.sh [N] [TASK...]
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
n=${1:-5}; shift || true
tasks=("$@"); [ ${#tasks[@]} -gt 0 ] || mapfile -t tasks < <(cd "$HERE" && ls -d */ | tr -d / | grep -v '^_')
bad=0
for t in "${tasks[@]}"; do
  modes=("reference $n" empty); for v in "$HERE/$t"/calib/*/; do [ -d "$v" ] && modes+=("$(basename "$v")"); done
  for m in "${modes[@]}"; do
    # shellcheck disable=SC2086
    if out=$("$HERE/check.sh" "$t" $m 2>&1); then echo "ok    $t $m"; else echo "FAIL  $t $m"; echo "$out" | sed 's/^/      /'; bad=1; fi
  done
done
exit $bad
