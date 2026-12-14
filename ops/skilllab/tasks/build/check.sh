#!/usr/bin/env bash
# Check a build task's hidden verifier in Docker, without a model:
#   ops/skilllab/tasks/build/check.sh TASK reference   the reference solution must score 1 on every group
#   ops/skilllab/tasks/build/check.sh TASK empty       the untouched starter must score low (the checks are not free)
# Prints the verifier output and the reward; exit 1 when the expectation does not hold.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
task=${1:?task}; mode=${2:-reference}
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
cp -r "$HERE/$task/environment" "$work/environment"; cp "$HERE/_shared/Dockerfile" "$work/environment/"
cp -r "$HERE/$task/tests" "$work/tests"; cp "$HERE/_shared/test.sh" "$HERE/_shared/lib.mjs" "$work/tests/"
cp -r "$HERE/$task/solution" "$work/solution"
image=skilllab-build-$task
docker build -q -t "$image" "$work/environment" >/dev/null
solve=true; [ "$mode" = reference ] && solve="sh /solution/solve.sh"
mkdir -p "$work/logs"
docker run --rm -v "$work/tests:/tests:ro" -v "$work/solution:/solution:ro" -v "$work/logs:/logs/verifier" "$image" \
  bash -c "$solve && sh /tests/test.sh" >/dev/null 2>&1 || true
cat "$work/logs/verifier-output.txt" 2>/dev/null | grep -v '^PASS' || true
reward=$(cat "$work/logs/reward.json"); echo "reward $reward"
low=$(echo "$reward" | jq '[.[]] | min'); mean=$(echo "$reward" | jq '[.[]] | add / length')
if [ "$mode" = reference ]; then [ "$low" = 1 ]; else awk "BEGIN{exit !($mean < 0.35)}"; fi
