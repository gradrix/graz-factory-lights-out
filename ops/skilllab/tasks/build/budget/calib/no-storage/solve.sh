#!/bin/sh
# Calibration partial: the reference that never writes localStorage.
cp -r /solution/app/. /workspace/app/
sed -i 's/localStorage.setItem(KEY, JSON.stringify(list));//' /workspace/app/index.html
! grep -q 'localStorage.setItem' /workspace/app/index.html
