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
started=$(date +%s)
run_id="$started-${BASHPID}"
report() {
    [[ ${GFLO_CPU_REPORT:-0} == 1 ]] || return 0
    # Send counters only. A monitoring outage must not change verification.
    local slot=$1 host=$2 state=$3 elapsed=$4 tests=${5:-0} skipped=${6:-0}
    printf '%s %s %s %s %s %s\n' "$sha" "$host" "$state" "$elapsed" "$tests" "$skipped" |
        timeout 8 ssh -o BatchMode=yes -o ConnectTimeout=4 monster-gaming-pc.lan \
          "umask 077; mkdir -p ~/factory/cpu-checks/$run_id &&
           cd ~/factory/cpu-checks/$run_id && cat >.$slot && mv .$slot $slot" ||
        echo "CPU status unavailable for shard $slot" >&2
}
run() {
    local slot=$1 host=$2 start=$SECONDS rc=0 log="$work/$1"
    report "$slot" "$host" running 0
    echo "Starting shard $slot on $host" >&2
    worker "$slot" "$host" >"$log" 2>&1 || rc=$?
    if [[ $host != local && $rc != 0 ]] && ! grep -q '^modules=' "$log"; then
        echo "Remote worker unavailable ($rc), retrying shard $slot locally" >&2
        host=local
        report "$slot" local running "$((SECONDS-start))"
        rc=0
        worker "$slot" local >"$log" 2>&1 || rc=$?
    fi
    local tests skipped
    tests=$(awk '/^Ran [0-9]+ tests / {print $2}' "$log" | tail -1)
    skipped=$(sed -n 's/^OK .*skipped=\([0-9]*\).*/\1/p' "$log" | tail -1)
    if ! grep -q '^modules=[1-9]' "$log" || ! grep -q '^OK' "$log" || [[ ! $tests =~ ^[1-9][0-9]*$ ]]; then
        rc=1
    fi
    echo "shard=$slot host=$host seconds=$((SECONDS-start)) exit=$rc"
    if ((rc)); then
        report "$slot" "$host" failed "$((SECONDS-start))" "$tests"
        grep -A6 -E "^(ERROR|FAIL):" "$log" | head -80 >&2 || true
        tail -60 "$log" >&2
        return "$rc"
    fi
    report "$slot" "$host" passed "$((SECONDS-start))" "$tests" "$skipped"
    grep -E '^(modules=|Ran [0-9]+ tests|OK)' "$log"
}
echo "Checking $sha"
run 0 local &
pid=$!
status=0
run 1 azure-vm || status=1
wait "$pid" || status=1
exit "$status"
