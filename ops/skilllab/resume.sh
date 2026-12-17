#!/usr/bin/env bash
# Standalone local cell. Pass the original cell.sh path and its exact arguments.
set -eu
cell=$1
shift
lab=${SKILLS_LAB:-$HOME/skills-lab}
out=
args=("$@")
while (( $# )); do
    if [[ $1 == --out ]]; then out=$2; break; fi
    shift
done
[[ -d $out && ${SKILLS_HOSTED:-0} == 0 ]] || exit 64
exec 9>"$out/resume.lock"
flock -n 9 || exit 73
for delay in 30 120 300 0; do
    [[ ! -e $lab/STOP && ! -e $out/STOP ]] || exit 130
    bash "$cell" "${args[@]}" && exit 0 || rc=$?
    [[ $rc == 75 && $delay != 0 ]] || exit "$rc"
    echo "Temporary cell interruption, retry in ${delay}s"
    sleep "$delay"
done
