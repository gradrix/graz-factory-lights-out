#!/bin/sh
# Calibration partial: the reference where a failed pair never turns back down (it keeps growing the face-up set).
cp -r /solution/app/. /workspace/app/
sed -i 's|  if (up.length === 2) up = \[\];  // a pair that did not match turns back down first|  // (never turned back)|' /workspace/app/logic.js
grep -q 'never turned back' /workspace/app/logic.js
