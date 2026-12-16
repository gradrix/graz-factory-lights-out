#!/usr/bin/env bash
# Parallel public-main verification. Only an already published tree can leave this host.
set -euo pipefail
cd "$(dirname "$0")/../.."
sha=$(git rev-parse HEAD)
published=$(git ls-remote https://github.com/gradrix/graz-factory-lights-out.git refs/heads/main)
[[ ${published%%[[:space:]]*} == "$sha" ]] || { echo "HEAD must match public main" >&2; exit 1; }
image=$(grep -o 'python:3[^ ]*' ops/check.sh)
[[ $image =~ ^python:3\.12@sha256:[a-f0-9]{64}$ ]]
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git archive "$sha" >"$work/tree.tar"
# Each shard runs the same snapshot with no bind mounts, credentials or container network.
worker() {
    local slot=$1 host=$2
    local -a command=(docker)
    if [[ $host != local ]]; then
        command=(docker --host "ssh://$host")
    fi
    timeout 660 "${command[@]}" run -i --rm --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --init --pids-limit 1024 --memory 2g --cpus 2 \
        --user 65534:65534 --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m -w /tmp \
        -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=.:tests "$image" \
        timeout 600 bash -ec '
            mkdir repo; cd repo; tar xf -
            modules=()
            i=0
            for file in tests/test*.py; do
                if ((i % 2 == $1)); then
                    name=${file#tests/}
                    modules+=("${name%.py}")
                fi
                i=$((i+1))
            done
            (("${#modules[@]}" > 0))
            echo "modules=${#modules[@]}"
            python -m unittest "${modules[@]}"
        ' bash "$slot" <"$work/tree.tar"
}
run() {
    local slot=$1 host=$2 start=$SECONDS rc=0 log="$work/$1"
    echo "Starting shard $slot on $host" >&2
    worker "$slot" "$host" >"$log" 2>&1 || rc=$?
    if [[ $host != local && $rc != 0 ]] && ! grep -q '^modules=' "$log"; then
        echo "Remote worker unavailable ($rc), retrying shard $slot locally" >&2
        host=local
        rc=0
        worker "$slot" local >"$log" 2>&1 || rc=$?
    fi
    echo "shard=$slot host=$host seconds=$((SECONDS-start)) exit=$rc"
    if ((rc)); then grep -A6 -E "^(ERROR|FAIL):" "$log" | head -80 >&2 || true; tail -60 "$log" >&2; return "$rc"; fi
    grep -E '^(modules=|Ran [0-9]+ tests|OK)' "$log"
    grep -q '^modules=[1-9]' "$log" && grep -q '^Ran [1-9][0-9]* tests' "$log" && grep -q '^OK' "$log"
}
echo "Checking $sha"
run 0 local &
pid=$!
status=0
run 1 azure-vm || status=1
wait "$pid" || status=1
exit "$status"
