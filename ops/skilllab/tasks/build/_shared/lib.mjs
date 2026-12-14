// Verifier harness of the build tasks: named check groups, each group's reward is the share of its checks passed.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const results = {};
let current = null;

export async function group(name, fn) {
  results[name] ??= { pass: 0, total: 0 };
  current = name;
  await fn();
}

export async function check(label, fn) {
  const r = results[current];
  r.total++;
  try {
    const ok = await Promise.race([fn(), new Promise((_, no) => setTimeout(() => no(new Error('timed out')), 20000))]);
    if (ok === false) throw new Error('returned false');
    r.pass++;
    console.log('PASS', current, '-', label);
  } catch (e) {
    console.log('FAIL', current, '-', label, '-', String(e?.stack ?? e).split('\n').slice(0, 3).join(' | ').slice(0, 400));
  }
}

export function assert(cond, message) {
  if (!cond) throw new Error(message || 'assertion failed');
}

export function finish() {
  const reward = {};
  for (const [k, v] of Object.entries(results)) reward[k] = v.total ? Math.round((v.pass / v.total) * 10000) / 10000 : 0;
  fs.mkdirSync('/logs/verifier', { recursive: true });
  fs.writeFileSync('/logs/verifier/reward.json', JSON.stringify(reward));
  console.log(JSON.stringify(reward));
}

// Import the agent's module; null when it is missing or does not load (every check using it then fails).
export async function load(file) {
  try {
    return await import(pathToFileURL(file).href + '?v=' + Date.now());
  } catch (e) {
    console.log('LOAD', file, String(e).slice(0, 300));
    return null;
  }
}

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css',
  '.json': 'application/json', '.png': 'image/png', '.svg': 'image/svg+xml' };

// Serve a directory on 127.0.0.1 (ES modules need http, not file://).
export function serve(dir) {
  return new Promise(resolve => {
    const server = http.createServer((req, res) => {
      const rel = decodeURIComponent(req.url.split('?')[0]).replace(/\/$/, '/index.html');
      const file = path.join(dir, path.normalize(rel));
      if (!file.startsWith(dir) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404); return res.end(); }
      res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
      fs.createReadStream(file).pipe(res);
    });
    server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${server.address().port}/` }));
  });
}

export async function browser() {
  const require = createRequire('/usr/lib/node_modules/');
  const { chromium } = require('playwright');
  return chromium.launch();
}

// Open a page, recording uncaught errors and console errors.
export async function open(b, url) {
  const page = await b.newPage({ viewport: { width: 900, height: 900 } });
  page.errors = [];
  page.on('pageerror', e => page.errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') page.errors.push(m.text()); });
  const response = await page.goto(url, { waitUntil: 'load', timeout: 15000 });
  if (!response || !response.ok()) throw new Error('GET ' + url + ' failed');
  await page.waitForTimeout(800);
  return page;
}

// Generic checks for a browser game: loads cleanly, draws something, responds over time and to keys, shows the score.
export async function gamePage(dir, keys, { minCells = 100 } = {}) {
  await group('page', async () => {
    let b = null, page = null, srv = null;
    try {
      srv = await serve(dir);
      b = await browser();
      page = await open(b, srv.url);
    } catch (e) { console.log('PAGE', String(e).slice(0, 300)); }
    await check('index.html loads without uncaught errors', async () => {
      assert(page, 'page did not open');
      assert(page.errors.length === 0, page.errors.join('; ').slice(0, 300));
    });
    await check(`draws a board (canvas or at least ${minCells} cells)`, async () => {
      const n = await page.evaluate(m => document.querySelectorAll('canvas').length ? m : document.querySelectorAll('body *').length, minCells);
      assert(n >= minCells, `found ${n} elements and no canvas`);
    });
    await check('screen is not blank', async () => {
      const shot = await page.screenshot();
      const colours = new Set();
      for (let i = 0; i < shot.length; i += 97) colours.add(shot[i]);
      assert(colours.size > 8, 'screenshot looks uniform');
    });
    await check('screen changes with play and keys', async () => {
      const before = await page.screenshot();
      for (const k of keys) { await page.keyboard.press(k); await page.waitForTimeout(120); }
      await page.waitForTimeout(1200);
      const after = await page.screenshot();
      assert(!before.equals(after), 'nothing changed on screen');
    });
    await check('shows a score', async () => {
      const text = await page.evaluate(() => document.body.innerText);
      const source = fs.readdirSync(dir).filter(f => /\.(html|m?js)$/.test(f)).map(f => fs.readFileSync(path.join(dir, f), "utf8")).join("\n");
      assert(/score/i.test(text) || (/fillText/.test(source) && /score/i.test(source)), "no visible score");
    });
    await check('still no errors after playing', async () => {
      assert(page.errors.length === 0, page.errors.join('; ').slice(0, 300));
    });
    if (b) await b.close();
    if (srv) srv.server.close();
  });
}
