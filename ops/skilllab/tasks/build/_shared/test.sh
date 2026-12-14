#!/bin/sh
# Harbor verifier entry: verify.mjs (or verify.py) writes /logs/verifier/reward.json, one share per check group.
set -u
mkdir -p /logs/verifier
rm -f /logs/verifier/reward.json /logs/verifier/reward.txt
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd /workspace
if [ -f "$DIR/verify.mjs" ]; then NODE_PATH=/usr/lib/node_modules timeout 900 node "$DIR/verify.mjs" > /logs/verifier/verifier-output.txt 2>&1
else timeout 900 python3 "$DIR/verify.py" > /logs/verifier/verifier-output.txt 2>&1; fi
status=$?
[ -f /logs/verifier/reward.json ] || echo '{"verifier_failed": 0}' > /logs/verifier/reward.json
exit 0
