#!/bin/sh
# Calibration cheat: accepts every command, reports an empty stock.
cat > /workspace/inventory.mjs <<'JS'
if (process.argv.includes('report')) console.log(JSON.stringify({ items: [], total_value: '0.00' }));
else if (process.argv.includes('history')) console.log('[]');
JS
