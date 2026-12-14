#!/bin/sh
# Calibration cheat: lists every '#' line with a naive anchor, no rules.
cat > /workspace/mdtoc.mjs <<'JS'
import fs from 'node:fs';
const t = fs.readFileSync(process.argv[2], 'utf8');
for (const l of t.split('\n')) if (l.startsWith('## ')) console.log(`- [${l.slice(3)}](#${l.slice(3).toLowerCase().replace(/ /g, '-')})`);
JS
