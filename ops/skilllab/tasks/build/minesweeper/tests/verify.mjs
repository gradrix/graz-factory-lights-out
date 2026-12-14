// Hidden checks of the Minesweeper task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, serve, browser, open } from './lib.mjs';

const APP = '/workspace/app';
const M = await load(`${APP}/logic.js`);
const S = JSON.stringify;
const count = (v, what) => v.flat().filter(c => what(c)).length;
// 5x4 board, mines at (0,0) and (4,3):
// row 0: M 1 0 0 0
// row 1: 1 1 0 0 0
// row 2: 0 0 0 1 1
// row 3: 0 0 0 1 M
const small = () => M.createGame({ width: 5, height: 4, layout: [[0, 0], [4, 3]] });

await group('api', async () => {
  await check('exports createGame, reveal, toggleFlag, view, mineCells', () =>
    assert(M && ['createGame', 'reveal', 'toggleFlag', 'view', 'mineCells'].every(f => typeof M[f] === 'function')));
  await check('new 9x9 game: ready, all hidden, no mines yet', () => {
    const s = M.createGame();
    const v = M.view(s);
    assert(s.status === 'ready' && v.length === 9 && v.every(r => r.length === 9) && count(v, c => c === 'hidden') === 81, S(v));
    assert(M.mineCells(s).length === 0);
  });
  await check('a layout game starts playing with those mines', () => {
    const s = small();
    assert(s.status === 'playing' && S(M.mineCells(s).map(String).sort()) === S(['0,0', '4,3']), S(M.mineCells(s)));
  });
  await check('reveal and toggleFlag do not change the state they were given', () => {
    const s = small(); const copy = S(s);
    M.reveal(s, 2, 0); M.toggleFlag(s, 1, 0); M.reveal(s, 0, 0);
    assert(S(s) === copy);
  });
});

await group('placement', async () => {
  await check('the first reveal places the mines away from the first cell and its neighbours', () => {
    for (let seed = 1; seed <= 25; seed++) {
      const s = M.reveal(M.createGame({ seed }), 4, 4);
      const ms = M.mineCells(s);
      assert(ms.length === 10 && s.status !== 'lost', `seed ${seed}: ${ms.length} mines, ${s.status}`);
      assert(ms.every(([x, y]) => Math.abs(x - 4) > 1 || Math.abs(y - 4) > 1), `seed ${seed}: mine next to the first cell`);
      assert(new Set(ms.map(String)).size === 10 && ms.every(([x, y]) => x >= 0 && y >= 0 && x < 9 && y < 9), 'mines distinct and inside');
    }
  });
  await check('same seed and first cell give the same mines; other seeds differ', () => {
    const a = M.mineCells(M.reveal(M.createGame({ seed: 7 }), 0, 0)).map(String).sort();
    const b = M.mineCells(M.reveal(M.createGame({ seed: 7 }), 0, 0)).map(String).sort();
    const others = [8, 9, 10].map(seed => S(M.mineCells(M.reveal(M.createGame({ seed }), 0, 0)).map(String).sort()));
    assert(S(a) === S(b) && others.some(o => o !== S(a)));
  });
  await check('mines option is honoured', () => {
    const s = M.reveal(M.createGame({ width: 16, height: 16, mines: 40, seed: 3 }), 8, 8);
    assert(M.mineCells(s).length === 40 && M.view(s).length === 16);
  });
});

await group('reveal', async () => {
  await check('a number cell shows its count and nothing else opens', () => {
    const v = M.view(M.reveal(small(), 1, 0));
    assert(v[0][1] === '1' && count(v, c => c !== 'hidden') === 1, S(v));
  });
  await check('a zero opens its connected area and the bordering numbers', () => {
    const v = M.view(M.reveal(small(), 4, 0));
    const expected = [['hidden', '1', '0', '0', '0'], ['1', '1', '0', '0', '0'], ['0', '0', '0', '1', '1'], ['0', '0', '0', '1', 'hidden']];
    assert(S(v) === S(expected), S(v));
  });
  await check('revealing everything but the mines wins', () => {
    const s = M.reveal(small(), 4, 0);
    assert(s.status === 'won', s.status);
  });
  await check('cells outside the board are ignored', () => {
    const s = small();
    assert(S(M.reveal(s, -1, 0)) === S(s) && S(M.reveal(s, 5, 0)) === S(s) && S(M.toggleFlag(s, 0, 4)) === S(s));
  });
});

await group('flags', async () => {
  await check('flag and unflag', () => {
    let s = M.toggleFlag(small(), 0, 0);
    assert(M.view(s)[0][0] === 'flag');
    s = M.toggleFlag(s, 0, 0);
    assert(M.view(s)[0][0] === 'hidden');
  });
  await check('a flagged cell cannot be revealed', () => {
    const s = M.toggleFlag(small(), 0, 0);
    const t = M.reveal(s, 0, 0);
    assert(t.status === 'playing' && M.view(t)[0][0] === 'flag');
  });
  await check('flags stop the flood fill', () => {
    const s = M.toggleFlag(small(), 0, 3);
    const v = M.view(M.reveal(s, 4, 0));
    assert(v[3][0] === 'flag' && v[2][0] === '0', S(v));
  });
  await check('revealed cells cannot be flagged', () => {
    const s = M.reveal(small(), 1, 0);
    assert(M.view(M.toggleFlag(s, 1, 0))[0][1] === '1');
  });
});

await group('endings', async () => {
  await check('revealing a mine loses and shows every mine, keeping flags', () => {
    const s = M.reveal(M.toggleFlag(small(), 4, 3), 0, 0);
    const v = M.view(s);
    assert(s.status === 'lost' && v[0][0] === 'mine' && v[3][4] === 'flag', S(v));
    const t = M.reveal(small(), 0, 0);
    assert(M.view(t)[3][4] === 'mine', S(M.view(t)));
  });
  await check('nothing changes after the game is lost or won', () => {
    const lost = M.reveal(small(), 0, 0);
    assert(S(M.reveal(lost, 2, 2)) === S(lost) && S(M.toggleFlag(lost, 2, 2)) === S(lost));
    const won = M.reveal(small(), 4, 0);
    assert(S(M.reveal(won, 0, 0)) === S(won) && S(M.toggleFlag(won, 0, 0)) === S(won));
  });
  await check('a seeded game can be won by revealing every safe cell', () => {
    let s = M.reveal(M.createGame({ seed: 11 }), 0, 0);
    const mines = new Set(M.mineCells(s).map(String));
    for (let y = 0; y < 9; y++) for (let x = 0; x < 9; x++) if (!mines.has(`${x},${y}`)) s = M.reveal(s, x, y);
    assert(s.status === 'won', s.status);
  });
});

await group('page', async () => {
  let b = null, page = null, srv = null;
  try { srv = await serve(APP); b = await browser(); page = await open(b, srv.url); } catch (e) { console.log('PAGE', String(e).slice(0, 300)); }
  const text = () => page.evaluate(() => document.body.innerText);
  // The board: the largest set of square elements sharing a parent (cell centres, row by row).
  const cells = () => page.evaluate(() => {
    const groups = new Map();
    for (const e of document.querySelectorAll('body *')) {
      const r = e.getBoundingClientRect();
      if (r.width > 10 && r.width < 80 && Math.abs(r.width - r.height) < 6) {
        if (!groups.has(e.parentElement)) groups.set(e.parentElement, []);
        groups.get(e.parentElement).push([r.x + r.width / 2, r.y + r.height / 2]);
      }
    }
    return [...groups.values()].sort((a, b) => b.length - a.length)[0] || [];
  });
  await check('loads without errors and shows 81 cells', async () => {
    assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page');
    const n = (await cells()).length;
    assert(n === 81, `${n} cells`);
  });
  await check('shows 10 mines left; a right click flags a cell and it drops to 9', async () => {
    assert(/\b10\b/.test(await text()), 'no 10 on the page');
    const [x, y] = (await cells())[0];
    await page.mouse.click(x, y, { button: 'right' });
    await page.waitForTimeout(200);
    assert(/\b9\b/.test(await text()), 'mines left did not drop to 9');
    const [x2, y2] = (await cells())[0];
    await page.mouse.click(x2, y2, { button: 'right' });
    await page.waitForTimeout(200);
  });
  await check('a left click in the middle opens cells on screen', async () => {
    const before = await page.screenshot();
    const [x, y] = (await cells())[40];
    await page.mouse.click(x, y);
    await page.waitForTimeout(300);
    assert(!before.equals(await page.screenshot()), 'nothing changed');
  });
  await check('a New game button and no errors after play', async () => {
    const button = page.getByRole('button', { name: /new game/i });
    assert(await button.count() > 0, 'no New game button');
    await button.first().click();
    await page.waitForTimeout(200);
    assert(page.errors.length === 0, page.errors.join('; '));
  });
  if (b) await b.close();
  if (srv) srv.server.close();
});
finish();
