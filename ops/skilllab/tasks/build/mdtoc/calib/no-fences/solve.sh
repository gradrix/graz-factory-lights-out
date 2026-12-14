#!/bin/sh
# Calibration partial: the reference without code-fence handling.
cp /solution/mdtoc.mjs /workspace/mdtoc.mjs
sed -i 's/  if (f) { fence = f\[1\]; continue; }/  if (false) { fence = f[1]; continue; }/' /workspace/mdtoc.mjs
grep -q 'if (false) { fence' /workspace/mdtoc.mjs
