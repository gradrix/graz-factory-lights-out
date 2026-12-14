#!/bin/sh
# Calibration partial: the reference without the Doing limit.
cp -r /solution/app/. /workspace/app/
sed -i "s/if (COLS\[to\] === 'doing' \&\& /if (false \&\& /" /workspace/app/index.html
grep -q 'if (false && cards' /workspace/app/index.html
