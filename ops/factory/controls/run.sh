#!/usr/bin/env bash
# Run from a frozen gflo checkout on the rig. The seed must be a verified dispatch_trial.
set -euo pipefail
out=$(realpath -m "$1")
parent=$(realpath "$2")
config=$(realpath "$3")
task=$(realpath "$4")
export PYTHONPATH=$PWD
dir=ops/factory
prior=$dir/dispatch_trial.json
base=$(jq -er '.memory[-1].commit' "$parent/record.json")
seed=$(jq -er '.integration' "$parent/stages/$(($(jq '.memory|length' "$parent/record.json")-1))/engine/record.json")
test "$(git -C "$seed" rev-parse HEAD)" = "$base"
mkdir "$out"
run_arm() {
    local arm=$1 casefile=$dir/controls/$2.json dest=$out/$2-$1
    local -a cmd
    if [[ $arm == factory ]]; then
        cmd=(python3 "$dir/project_run.py" "$dest" "$casefile" "$config" --parent "$parent" --prior-case "$prior")
    else
        cmd=(python3 "$dir/solo.py" "$dest" "$seed" "$casefile" "$prior" "$config" "$task")
        if [[ $arm == skill ]]; then
            cmd+=(--skill "$dir/skills/factory-solo/SKILL.md")
        fi
    fi
    echo "$(date -Is) $arm $2"
    local status=0
    "$HOME/.local/bin/gpu-lease" run --class factory --name "factory:$arm-$2" -- "${cmd[@]}" >"$dest.log" 2>&1 || status=$?
    echo "$status" >"$dest.exit"
}
for arm in skill factory solo; do run_arm "$arm" bulk_close; done
for arm in solo skill factory; do run_arm "$arm" literal_search; done
