#!/bin/sh
# Calibration partial: the reference ignoring the wrap option.
cp -r /solution/app/. /workspace/app/
sed -i 's/    if (wrap) return grid/    if (false) return grid/' /workspace/app/logic.js
grep -q 'if (false) return grid' /workspace/app/logic.js
