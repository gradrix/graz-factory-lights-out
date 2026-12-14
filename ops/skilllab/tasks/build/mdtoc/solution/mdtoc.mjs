import fs from 'node:fs';

function fail(code, message) { process.stderr.write(message + '\n'); process.exit(code); }

const args = process.argv.slice(2);
let file = null, depth = 3, write = false;
for (let i = 0; i < args.length; i++) {
  const a = args[i];
  if (a === '--write') write = true;
  else if (a === '--max-depth') {
    const v = args[++i];
    if (!/^\d+$/.test(v || '') || +v < 2 || +v > 6) fail(2, '--max-depth must be a whole number from 2 to 6');
    depth = +v;
  } else if (a.startsWith('-')) fail(2, 'unknown option ' + a);
  else if (file === null) file = a;
  else fail(2, 'one file only');
}
if (file === null) fail(2, 'usage: mdtoc.mjs FILE [--max-depth N] [--write]');

let text;
try { text = fs.readFileSync(file, 'utf8'); } catch (e) { fail(1, `cannot read ${file}: ${e.code || e.message}`); }

const plain = s => s
  .replace(/`([^`]*)`/g, '$1')
  .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
  .replace(/(\*\*|__)(.+?)\1/g, '$2')
  .replace(/(\*|_)(.+?)\1/g, '$2')
  .trim();
const slugBase = s => s.toLowerCase().replace(/[^\p{L}\p{N} _-]/gu, '').replace(/ /g, '-');

const lines = text.split('\n');
const used = new Set();
const toc = [];
let fence = null;
for (const line of lines) {
  const f = line.match(/^(```|~~~)/);
  if (fence) { if (f && f[1] === fence) fence = null; continue; }
  if (f) { fence = f[1]; continue; }
  const h = line.match(/^ {0,3}(#{1,6}) +(.*?)(?: +#+)? *$/) || line.match(/^ {0,3}(#{1,6})$/);
  if (!h) continue;
  const level = h[1].length, title = plain(h[2] || '');
  let slug = slugBase(title), n = 0;
  const base = slug;
  while (used.has(slug)) slug = `${base}-${++n}`;
  used.add(slug);
  if (level >= 2 && level <= depth) toc.push(`${'  '.repeat(level - 2)}- [${title}](#${slug})`);
}

if (!write) { if (toc.length) process.stdout.write(toc.join('\n') + '\n'); process.exit(0); }
const start = lines.findIndex(l => l.trim() === '<!-- toc -->');
const stop = lines.findIndex((l, i) => i > start && l.trim() === '<!-- tocstop -->');
if (start < 0 || stop < 0) fail(1, `${file}: needs <!-- toc --> and <!-- tocstop --> lines`);
fs.writeFileSync(file, [...lines.slice(0, start + 1), ...toc, ...lines.slice(stop)].join('\n'));
