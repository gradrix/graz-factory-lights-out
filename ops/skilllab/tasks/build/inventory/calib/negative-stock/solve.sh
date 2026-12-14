#!/bin/sh
# Calibration partial: the reference that lets stock go below zero.
cp /solution/inventory.mjs /workspace/inventory.mjs
sed -i 's/    if (it.qty < q) refuse(/    if (false) refuse(/' /workspace/inventory.mjs
grep -q 'if (false) refuse' /workspace/inventory.mjs
