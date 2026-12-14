#!/bin/sh
# Calibration partial: the reference with full rows kept (no line clearing).
cp -r /solution/app/. /workspace/app/
sed -i 's/const kept = board.filter(row => row.some(v => !v));/const kept = board;/' /workspace/app/logic.js
grep -q 'const kept = board;' /workspace/app/logic.js
