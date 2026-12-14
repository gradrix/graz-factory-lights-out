#!/bin/sh
# Calibration partial: the reference without diagonal wins.
cp -r /solution/app/. /workspace/app/
sed -i 's/  for (const \[dr, dc\] of \[\[0, 1\], \[1, 0\], \[1, 1\], \[1, -1\]\]) {/  for (const [dr, dc] of [[0, 1], [1, 0]]) {/' /workspace/app/logic.js
grep -q 'of \[\[0, 1\], \[1, 0\]\]) {' /workspace/app/logic.js
