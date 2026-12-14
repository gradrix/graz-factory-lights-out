#!/usr/bin/env bash
# Write the boilerplate of a build task: TASK/task.toml, TASK/solution/solve.sh, TASK/environment/repository/.
#   new_task.sh TASK SPLIT ARTIFACT DESCRIPTION KEYWORDS
# e.g. new_task.sh minesweeper search /workspace/app "Build a browser Minesweeper..." '"build", "game"'
# The instruction, the hidden checks (tests/verify.mjs or verify.py), the reference (solution/) and calibration
# variants (calib/) are written by hand. SPLIT is search or heldout: held-out tasks never steer a skill's wording.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
t=$1 split=$2 artifact=$3 desc=$4 kw=$5
mkdir -p "$HERE/$t/tests" "$HERE/$t/solution" "$HERE/$t/environment/repository"
cat > "$HERE/$t/task.toml" <<TOML
schema_version = "1.3"
artifacts = [ "$artifact",]

[task]
name = "skilllab-build/$t"
description = "$desc"
keywords = [ $kw,]

[metadata]
archetype = "build"
complexity = "extended"
split = "$split"

[verifier]
network_mode = "public"
timeout_sec = 900.0

[agent]
network_mode = "public"
timeout_sec = 2400.0

[environment]
network_mode = "public"
build_timeout_sec = 1800.0
os = "linux"
cpus = 2
memory_mb = 4096
storage_mb = 8192
TOML
if [ "$artifact" = /workspace/app ]; then
  mkdir -p "$HERE/$t/environment/repository/app" "$HERE/$t/solution/app"
  echo "{ \"name\": \"$t\", \"private\": true, \"type\": \"module\" }" > "$HERE/$t/environment/repository/app/package.json"
  printf '#!/bin/sh\n# Reference solution: proves the hidden checks can all pass.\ncp -r "$(dirname "$0")/app/." /workspace/app/\n' > "$HERE/$t/solution/solve.sh"
else
  f=$(basename "$artifact")
  touch "$HERE/$t/environment/repository/.keep"
  printf '#!/bin/sh\n# Reference solution: proves the hidden checks can all pass.\ncp "$(dirname "$0")/%s" %s\n' "$f" "$artifact" > "$HERE/$t/solution/solve.sh"
fi
chmod +x "$HERE/$t/solution/solve.sh"
