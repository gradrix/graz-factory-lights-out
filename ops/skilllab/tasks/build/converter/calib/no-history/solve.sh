#!/bin/sh
# Calibration partial: the reference that never writes the history to localStorage.
cp -r /solution/app/. /workspace/app/
sed -i 's/ localStorage.setItem(KEY, JSON.stringify(history));//' /workspace/app/index.html
! grep -q 'localStorage.setItem' /workspace/app/index.html
