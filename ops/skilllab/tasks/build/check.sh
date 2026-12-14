#!/usr/bin/env bash
# Calibrate a build task's hidden verifier in Docker, without a model:
#   check.sh TASK reference [N]   the reference solution must score 1 on every group, N times in a row (flaky checks)
#   check.sh TASK empty           the untouched starter must score low (the checks are not free)
#   check.sh TASK VARIANT         TASK/calib/VARIANT/solve.sh (a partial or cheating solution) must score inside the
#                                 bands of its expect.json: "mean": [lo, hi] and per group "groups": {name: [lo, hi]}
# Prints the failed checks and the reward of each run; exit 1 when an expectation does not hold.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
task=${1:?task}; mode=${2:-reference}; repeat=${3:-1}
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
cp -r "$HERE/$task/environment" "$work/environment"; cp "$HERE/_shared/Dockerfile" "$work/environment/"
cp -r "$HERE/$task/tests" "$work/tests"; cp "$HERE/_shared/test.sh" "$HERE/_shared/lib.mjs" "$work/tests/"
cp -r "$HERE/$task/solution" "$work/solution"
mkdir -p "$work/calib"; cp -r "$HERE/_shared/calib" "$work/calib/_shared"
[ -d "$HERE/$task/calib" ] && cp -r "$HERE/$task/calib/." "$work/calib/"
image=skilllab-build-$task
docker build -q -t "$image" "$work/environment" >/dev/null
case $mode in
  reference) solve="sh /solution/solve.sh" ;;
  empty) solve=true ;;
  *) [ -f "$work/calib/$mode/solve.sh" ] || { echo "no variant $mode for $task"; exit 2; }; solve="sh /calib/$mode/solve.sh" ;;
esac
ok=0
for i in $(seq "$repeat"); do
  rm -rf "$work/logs"; mkdir -p "$work/logs"
  docker run --rm -v "$work/tests:/tests:ro" -v "$work/solution:/solution:ro" -v "$work/calib:/calib:ro" \
    -v "$work/logs:/logs/verifier" "$image" bash -c "$solve || echo SOLVE_FAILED >&2; sh /tests/test.sh" >"$work/run.log" 2>&1 || true
  grep -q SOLVE_FAILED "$work/run.log" && { echo "run $i: the $mode solution did not apply"; ok=1; continue; }
  grep -v '^PASS' "$work/logs/verifier-output.txt" 2>/dev/null | sed "s/^/  /" || true
  reward=$(cat "$work/logs/reward.json"); echo "run $i reward $(echo "$reward" | jq -c .)"
  case $mode in
    reference) [ "$(echo "$reward" | jq '[.[]] | min')" = 1 ] || ok=1 ;;
    empty) echo "$reward" | jq -e '([.[]] | add / length) < 0.35' >/dev/null || ok=1 ;;
    *) jq -n -e --argjson r "$reward" --slurpfile x "$work/calib/$mode/expect.json" '
         ($x[0]) as $x | ([$r[]] | add / length) as $m
         | ($m >= $x.mean[0] and $m <= $x.mean[1])
           and all(($x.groups // {}) | to_entries[]; ($r[.key] // -1) as $v | $v >= .value[0] and $v <= .value[1])' >/dev/null \
         || { echo "  outside the expected bands: $(jq -c . "$work/calib/$mode/expect.json")"; ok=1; } ;;
  esac
done
exit $ok
