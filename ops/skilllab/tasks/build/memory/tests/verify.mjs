// Hidden checks of the memory game task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, serve, browser, open } from './lib.mjs';

const M = await load('/workspace/app/logic.js');
const S = JSON.stringify;
const up = s => M.view(s).filter(v => v !== null).length;
// Indexes of the two cards of value v, and of a card of another value.
const pairOf = (s, v) => M.values(s).map((x, i) => (x === v ? i : -1)).filter(i => i >= 0);
const other = (s, v) => M.values(s).findIndex(x => x !== v);
const flips = (s, idx) => { for (const i of idx) s = M.flip(s, i); return s; };

await group('dealing', async () => {
  await check('exports createGame, flip, view, values', () => assert(M && ['createGame', 'flip', 'view', 'values'].every(f => typeof M[f] === 'function')));
  await check('16 cards, each value 0-7 twice, all face down', () => {
    const s = M.createGame();
    const v = M.values(s);
    assert(v.length === 16 && [0, 1, 2, 3, 4, 5, 6, 7].every(x => v.filter(y => y === x).length === 2), S(v));
    assert(S(M.view(s)) === S(Array(16).fill(null)) && s.moves === 0 && s.found === 0 && s.won === false);
  });
  await check('pairs option', () => {
    const v = M.values(M.createGame({ pairs: 3, seed: 4 }));
    assert(v.length === 6 && S([...v].sort()) === S([0, 0, 1, 1, 2, 2]), S(v));
  });
  await check('the same seed deals the same cards; seeds differ; cards are shuffled', () => {
    assert(S(M.values(M.createGame({ seed: 9 }))) === S(M.values(M.createGame({ seed: 9 }))));
    const deals = new Set([1, 2, 3, 4, 5].map(seed => S(M.values(M.createGame({ seed })))));
    assert(deals.size >= 4, deals.size + ' different deals');
    assert(![...deals].includes(S([0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7])), 'not shuffled');
  });
  await check('flip does not change the state it was given', () => {
    const s = M.createGame(); const copy = S(s);
    M.flip(s, 0); M.flip(M.flip(s, 0), 1);
    assert(S(s) === copy);
  });
});

await group('matching', async () => {
  await check('one flip shows one card', () => {
    const s = M.createGame({ seed: 3 });
    const t = M.flip(s, 5);
    assert(up(t) === 1 && M.view(t)[5] === M.values(s)[5] && t.moves === 0);
  });
  await check('a matching pair stays up and counts', () => {
    const s = M.createGame({ seed: 3 });
    const t = flips(s, pairOf(s, 2));
    assert(t.found === 1 && t.moves === 1 && up(t) === 2, S(M.view(t)));
    const u = M.flip(t, other(s, 2));
    assert(up(u) === 3, 'the pair must stay up');
  });
  await check('a pair that does not match stays up until the next flip, then turns down', () => {
    const s = M.createGame({ seed: 3 });
    const [a] = pairOf(s, 1), b = other(s, 1);
    const t = flips(s, [a, b]);
    assert(t.moves === 1 && t.found === 0 && up(t) === 2, 'both shown after the move');
    const c = M.values(s).findIndex((x, i) => i !== a && i !== b && x !== M.values(s)[a] && x !== M.values(s)[b]);
    const u = M.flip(t, c);
    assert(up(u) === 1 && M.view(u)[c] !== null && M.view(u)[a] === null && M.view(u)[b] === null, S(M.view(u)));
  });
  await check('flipping one of a failed pair again turns it up alone', () => {
    const s = M.createGame({ seed: 3 });
    const [a] = pairOf(s, 1), b = other(s, 1);
    const u = M.flip(flips(s, [a, b]), a);
    assert(up(u) === 1 && M.view(u)[a] !== null, S(M.view(u)));
  });
});

await group('ignored', async () => {
  await check('flipping a face-up card does nothing', () => {
    const t = M.flip(M.createGame(), 4);
    assert(S(M.flip(t, 4)) === S(t));
  });
  await check('flipping a matched card does nothing', () => {
    const s = M.createGame({ seed: 6 });
    const t = flips(s, pairOf(s, 0));
    assert(S(M.flip(t, pairOf(s, 0)[0])) === S(t));
  });
  await check('indexes outside the cards do nothing', () => {
    const s = M.createGame();
    assert(S(M.flip(s, -1)) === S(s) && S(M.flip(s, 16)) === S(s) && S(M.flip(s, 1.5)) === S(s));
  });
});

await group('winning', async () => {
  await check('finding every pair wins, with one move per pair', () => {
    const s = M.createGame({ seed: 12 });
    let t = s;
    for (let v = 0; v < 8; v++) t = flips(t, pairOf(s, v));
    assert(t.won === true && t.found === 8 && t.moves === 8 && up(t) === 16, S(t));
  });
  await check('moves count failed pairs too', () => {
    const s = M.createGame({ seed: 12 });
    let t = flips(s, [pairOf(s, 0)[0], other(s, 0)]);
    for (let v = 0; v < 8; v++) t = flips(t, pairOf(s, v));
    assert(t.won === true && t.moves === 9, 'moves ' + t.moves);
  });
  await check('nothing changes after winning', () => {
    const s = M.createGame({ seed: 12 });
    let t = s;
    for (let v = 0; v < 8; v++) t = flips(t, pairOf(s, v));
    assert(S(M.flip(t, 0)) === S(t));
  });
});

await group('page', async () => {
  let b = null, page = null, srv = null;
  try { srv = await serve('/workspace/app'); b = await browser(); page = await open(b, srv.url); } catch (e) { console.log('PAGE', String(e).slice(0, 300)); }
  const cards = () => page.evaluate(() => {
    const groups = new Map();
    for (const e of document.querySelectorAll('body *')) {
      const r = e.getBoundingClientRect();
      if (r.width > 20 && r.width < 200 && r.height > 20 && r.height < 200) {
        if (!groups.has(e.parentElement)) groups.set(e.parentElement, []);
        groups.get(e.parentElement).push([r.x + r.width / 2, r.y + r.height / 2]);
      }
    }
    return [...groups.values()].sort((a, b) => b.length - a.length)[0] || [];
  });
  const num = async label => { const m = (await page.evaluate(() => document.body.innerText)).match(new RegExp(label + '\\D*(\\d+)', 'i')); return m ? Number(m[1]) : null; };
  await check('loads without errors and shows 16 cards and 0 moves', async () => {
    assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page');
    assert((await cards()).length === 16, (await cards()).length + ' cards');
    assert(await num('moves') === 0, 'moves ' + await num('moves'));
  });
  await check('clicking a card turns it over on screen', async () => {
    const before = await page.screenshot();
    const [x, y] = (await cards())[0];
    await page.mouse.click(x, y);
    await page.waitForTimeout(250);
    assert(!before.equals(await page.screenshot()), 'nothing changed');
  });
  await check('a second card makes one move', async () => {
    const [x, y] = (await cards())[1];
    await page.mouse.click(x, y);
    await page.waitForTimeout(250);
    assert(await num('moves') === 1, 'moves ' + await num('moves'));
  });
  await check('New game deals again; no errors', async () => {
    const button = page.getByRole('button', { name: /new game/i });
    assert(await button.count() > 0, 'no New game button');
    await button.first().click();
    await page.waitForTimeout(250);
    assert(await num('moves') === 0 && page.errors.length === 0, page.errors.join('; '));
  });
  if (b) await b.close();
  if (srv) srv.server.close();
});
finish();
