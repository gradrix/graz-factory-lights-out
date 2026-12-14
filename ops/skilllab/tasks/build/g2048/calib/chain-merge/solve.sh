#!/bin/sh
# Calibration partial: the reference where a merged tile can merge again in the same move.
cp -r /solution/app/. /workspace/app/
sed -i 's/    if (tiles\[i\] === tiles\[i + 1\]) { out.push(tiles\[i\] \* 2); gained += tiles\[i\] \* 2; i++; }/    if (tiles[i] === tiles[i + 1]) { tiles.splice(i, 2, tiles[i] * 2); gained += tiles[i]; i -= 2; if (i < -1) i = -1; continue; }/' /workspace/app/logic.js
grep -q 'tiles.splice' /workspace/app/logic.js
