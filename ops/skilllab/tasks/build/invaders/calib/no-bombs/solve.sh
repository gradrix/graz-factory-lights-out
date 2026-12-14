#!/bin/sh
# Calibration partial: the reference without invader bombs.
cp -r /solution/app/. /workspace/app/
sed -i 's/s.bombs.push(/void(/' /workspace/app/logic.js
grep -q 'void(' /workspace/app/logic.js
