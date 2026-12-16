#!/usr/bin/env bash
# Public HEAD by default. The controller can explicitly verify the staged tree before publication.
set -euo pipefail
cd "$(dirname "$0")/../.."
placement=${GFLO_CPU_PLACEMENT:-distributed}
case "$placement" in distributed|local) ;; *) echo "Invalid CPU placement" >&2; exit 2 ;; esac
case "${1:-}" in
    --staged)
        sha=$(git write-tree)
        echo "Verifying staged Git tree"
        ;;
    "")
        sha=$(git rev-parse HEAD)
        published=$(git ls-remote https://github.com/gradrix/graz-factory-lights-out.git refs/heads/main)
        [[ ${published%%[[:space:]]*} == "$sha" ]] || { echo "HEAD must match public main" >&2; exit 1; }
        ;;
    *) echo "Usage: cpu_check.sh [--staged]" >&2; exit 2 ;;
esac
image=$(grep -o 'python:3[^ ]*' ops/check.sh)
[[ $image =~ ^python:3\.12@sha256:[a-f0-9]{64}$ ]]
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git archive "$sha" >"$work/tree.tar"
# Each shard runs the same snapshot with no bind mounts, credentials or container network.
# A single SSH channel per worker avoids exhausting multiplexed Docker API sessions.
remote_docker() {
    local cmd
    printf -v cmd '%q ' docker "$@"
    timeout 660 ssh -T -o BatchMode=yes -o ConnectTimeout=8 azure-vm "$cmd"
}
worker() {
    local slot=$1 host=$2
    local -a command=(timeout 660 docker)
    local memory=2g
    if [[ $host != local ]]; then
        memory=3300m
        command=(remote_docker)
    fi
    "${command[@]}" run -i --rm --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --init --pids-limit 1024 --memory "$memory" --cpus 2 --cpu-shares 128 \
        --user 65534:65534 --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m -w /tmp \
        -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=.:tests "$image" \
        timeout 600 bash -ec '
            mkdir repo; cd repo; tar xf -
            python - "$1" "$2" <<PY
import hashlib, sys, unittest

def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item

slot, count = map(int, sys.argv[1:])
tests = list(cases(unittest.defaultTestLoader.discover("tests")))
fingerprint = hashlib.sha256(repr([t.id() for t in tests]).encode()).hexdigest()
# Keep shared fixtures together, including classes that skip during setup.
owners = {}
selected = []
for index, case in enumerate(tests):
    cls = type(case)
    module = sys.modules[cls.__module__]
    if hasattr(module, "setUpModule") or hasattr(module, "tearDownModule"):
        index = owners.setdefault(module, index)
    elif any(name in base.__dict__ for base in cls.__mro__ if base is not unittest.TestCase
             for name in ("setUpClass", "tearDownClass")):
        index = owners.setdefault(cls, index)
    if index % count == slot:
        selected.append(case)
print("suite=", fingerprint, len(tests), flush=True)
if not selected or unittest.defaultTestLoader.errors:
    raise SystemExit("Empty shard or failed test discovery")
result = unittest.TextTestRunner(durations=5).run(unittest.TestSuite(selected))
sys.exit(0 if result.wasSuccessful() else 1)
PY
        ' bash "$slot" "$slots" <"$work/tree.tar"
}
slots=${GFLO_CPU_SHARDS:-5}
[[ $slots == 2 || $slots == 5 ]] || exit 2
started=$(date +%s)
run_id="$started-${BASHPID}-$slots"
if [[ $placement == local ]]; then run_id+="-local"; fi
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
    if [[ $host != local && $rc != 0 ]] && ! grep -q '^suite= ' "$log"; then
        echo "Remote worker unavailable ($rc), retrying shard $slot locally" >&2
        host=local
        report "$slot" local running "$((SECONDS-start))"
        rc=0
        worker "$slot" local >"$log" 2>&1 || rc=$?
    fi
    local tests skipped
    tests=$(awk '/^Ran [0-9]+ tests / {print $2}' "$log" | tail -1)
    skipped=$(sed -n 's/^OK .*skipped=\([0-9]*\).*/\1/p' "$log" | tail -1)
    if ! grep -q '^suite= ' "$log" || ! grep -q '^OK' "$log" || [[ ! $tests =~ ^[1-9][0-9]*$ ]]; then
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
    grep -E '^(suite= |Ran [0-9]+ tests|OK)' "$log"
}
echo "Checking $sha"
pids=()
run 0 local &
pids+=("$!")
for ((slot=1;slot<slots;slot++)); do
    host=azure-vm
    if [[ $placement == local ]]; then host=local; fi
    run "$slot" "$host" &
    pids+=("$!")
done
status=0
for pid in "${pids[@]}"; do
    wait "$pid" || status=1
done
if ((status==0)); then
    for ((slot=1;slot<slots;slot++)); do
        if [[ $(grep '^suite= ' "$work/$slot") != "$(grep '^suite= ' "$work/0")" ]]; then
            echo "Workers discovered different suites" >&2
            exit 1
        fi
    done
fi
exit "$status"
