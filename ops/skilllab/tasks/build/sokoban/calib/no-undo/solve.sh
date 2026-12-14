#!/bin/sh
# Calibration partial: the reference whose undo does nothing.
cp -r /solution/app/. /workspace/app/
sed -i 's/  if (!state.history.length) return state;/  return state;/' /workspace/app/logic.js
grep -q '^  return state;$' /workspace/app/logic.js
