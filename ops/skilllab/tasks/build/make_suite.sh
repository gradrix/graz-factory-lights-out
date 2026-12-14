#!/usr/bin/env bash
# Assemble the build tasks into a Harbor suite (one directory per task, shared image and verifier harness copied in):
#   ops/skilllab/tasks/build/make_suite.sh DEST     e.g. ~/skills-lab/suites/build-lite-v1 on the rig
# A suite is frozen once an experiment uses it: change a task, then assemble a new version (build-lite-v2), so rows of
# one experiment always come from the same tasks. Refuses to overwrite an existing DEST.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
dest=${1:?destination directory}
[ -e "$dest" ] && { echo "$dest exists; assemble a new version instead" >&2; exit 1; }
mkdir -p "$dest"
for t in "$HERE"/*/task.toml; do
  task=$(basename "$(dirname "$t")"); src=$HERE/$task
  cp -r "$src" "$dest/$task" && rm -rf "$dest/$task/calib"  # calibration variants stay out of a suite
  cp "$HERE/_shared/Dockerfile" "$dest/$task/environment/Dockerfile"
  cp "$HERE/_shared/test.sh" "$HERE/_shared/lib.mjs" "$dest/$task/tests/"
  chmod +x "$dest/$task/tests/test.sh" "$dest/$task/solution/solve.sh"
done
( cd "$dest" && ls -d */ | tr -d / ) > "$dest/TASKS"
echo "suite $dest: $(wc -l < "$dest/TASKS") tasks"
