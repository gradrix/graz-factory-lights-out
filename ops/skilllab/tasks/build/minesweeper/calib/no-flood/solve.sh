#!/bin/sh
# Calibration partial: the reference without the flood fill (a zero opens only itself).
cp -r /solution/app/. /workspace/app/
sed -i 's/if (count(s, mines, a, b) === 0) for/if (false) for/' /workspace/app/logic.js
grep -q 'if (false) for' /workspace/app/logic.js
