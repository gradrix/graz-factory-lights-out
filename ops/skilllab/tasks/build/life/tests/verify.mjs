// Hidden checks of the Game of Life task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, serve, browser, open } from './lib.mjs';

const L = await load('/workspace/app/logic.js');
const S = JSON.stringify;
const g = rows => rows.map(r => [...r].map(c => (c === 'O' ? 1 : 0)));
const blank = (w, h) => Array.from({ length: h }, () => Array(w).fill(0));
const rep = (grid, n, o) => { for (let i = 0; i < n; i++) grid = L.step(grid, o); return grid; };

await group('rules', async () => {
  await check('exports step, toggle, population, fromRLE', () => assert(L && ['step', 'toggle', 'population', 'fromRLE'].every(f => typeof L[f] === 'function')));
  await check('a blinker oscillates', () => {
    const a = g(['.....', '..O..', '..O..', '..O..', '.....']);
    const b = g(['.....', '.....', '.OOO.', '.....', '.....']);
    assert(S(L.step(a)) === S(b) && S(L.step(b)) === S(a), S(L.step(a)));
  });
  await check('a block is still, a lonely cell dies, three in an L make a block', () => {
    const block = g(['....', '.OO.', '.OO.', '....']);
    assert(S(L.step(block)) === S(block));
    assert(L.population(L.step(g(['...', '.O.', '...']))) === 0);
    assert(S(L.step(g(['OO', 'O.']))) === S(g(['OO', 'OO'])));
  });
  await check('overcrowded cells die', () => {
    const t = L.step(g(['OOO', 'OOO', 'OOO']));
    assert(S(t) === S(g(['O.O', '...', 'O.O'])), S(t));
  });
  await check('step does not change its input and keeps the size', () => {
    const a = g(['.O.', '.O.', '.O.']), copy = S(a);
    const b = L.step(a);
    assert(S(a) === copy && b.length === 3 && b.every(r => r.length === 3));
  });
});

await group('edges', async () => {
  await check('without wrap, beyond the edge is dead', () => {
    const a = g(['O.O', '...', '...']);
    assert(L.population(L.step(a)) === 0);
    const t = L.step(g(['.OO', '.OO', '...']));
    assert(S(t) === S(g(['.OO', '.OO', '...'])));
  });
  await check('with wrap, a blinker across the side edge still blinks', () => {
    const a = g(['.....', '.....', 'OO..O', '.....', '.....']);
    const b = L.step(a, { wrap: true });
    assert(S(b) === S(g(['.....', 'O....', 'O....', 'O....', '.....'])), S(b));
  });
  await check('with wrap, a glider returns after crossing the board', () => {
    let a = blank(8, 8);
    for (const [x, y] of [[1, 0], [2, 1], [0, 2], [1, 2], [2, 2]]) a[y][x] = 1;
    const b = rep(a, 32, { wrap: true });
    assert(S(b) === S(a), 'glider did not come back after 32 generations on an 8x8 torus');
    assert(L.population(rep(a, 32)) !== 5 || S(rep(a, 32)) !== S(a), 'without wrap it should not come back');
  });
});

await group('toggle', async () => {
  await check('toggle flips one cell and returns a new grid', () => {
    const a = blank(3, 2), t = L.toggle(a, 2, 1);
    assert(t[1][2] === 1 && L.population(t) === 1 && L.population(a) === 0);
    assert(L.toggle(t, 2, 1)[1][2] === 0);
  });
  await check('outside the board returns an equal copy', () => {
    const a = g(['O.', '.O']);
    assert(S(L.toggle(a, 5, 0)) === S(a) && S(L.toggle(a, 0, -1)) === S(a));
  });
  await check('population counts live cells', () => assert(L.population(g(['OO.', '.O.', '...'])) === 3));
});

await group('rle', async () => {
  await check('a glider with header and comment', () => {
    const t = L.fromRLE('#N Glider\n#C a comment\nx = 3, y = 3, rule = B3/S23\nbob$2bo$3o!', 5, 4);
    assert(S(t) === S(g(['.O...', '..O..', 'OOO..', '.....'])), S(t));
  });
  await check('runs, empty rows and line breaks', () => {
    const t = L.fromRLE('x = 4, y = 4\n4o2$\nb2o\nb!', 5, 4);
    assert(S(t) === S(g(['OOOO.', '.....', '.OO..', '.....'])), S(t));
  });
  await check('patterns beyond the grid are cut off', () => {
    const t = L.fromRLE('10o$o!', 3, 1);
    assert(S(t) === S(g(['OOO'])), S(t));
  });
  await check('a Gosper gun has 36 cells and grows', () => {
    const gun = 'x = 36, y = 9, rule = B3/S23\n24bo$22bobo$12b2o6b2o12b2o$11bo3bo4b2o12b2o$2o8bo5bo3b2o$2o8bo3bob2o4bobo$10bo5bo7bo$11bo3bo$12b2o!';
    const t = L.fromRLE(gun, 50, 30);
    assert(L.population(t) === 36, 'population ' + L.population(t));
    assert(L.population(rep(t, 60)) > 36, 'the gun should have fired gliders');
  });
  await check('invalid text throws', () => {
    assert(L.population(L.fromRLE('3o!', 3, 1)) === 3, 'valid text must parse first');
    for (const bad of ['3q$!', 'x = 3, y = 3\nabc!', '']) {
      let threw = false;
      try { L.fromRLE(bad, 5, 5); } catch (e) { threw = e instanceof Error; }
      assert(threw, 'no error for ' + S(bad));
    }
  });
});

await group('page', async () => {
  let b = null, page = null, srv = null;
  try { srv = await serve('/workspace/app'); b = await browser(); page = await open(b, srv.url); } catch (e) { console.log('PAGE', String(e).slice(0, 300)); }
  const num = async label => { const m = (await page.evaluate(() => document.body.innerText)).match(new RegExp(label + '\\D*(\\d+)', 'i')); return m ? Number(m[1]) : null; };
  const press = async name => { await page.getByRole('button', { name, exact: true }).first().click(); await page.waitForTimeout(150); };
  await check('loads without errors, generation and population at 0', async () => {
    assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page');
    assert(await num('generation') === 0 && await num('population') === 0, 'counters');
  });
  await check('Glider places 5 cells; Step advances one generation', async () => {
    await press('Glider');
    assert(await num('population') === 5, 'population ' + await num('population'));
    const before = await page.screenshot();
    await press('Step');
    assert(await num('generation') === 1 && await num('population') === 5, 'after a step');
    assert(!before.equals(await page.screenshot()), 'the board did not change on screen');
  });
  await check('Start runs and turns into Pause; Pause stops', async () => {
    await press('Start');
    await page.waitForTimeout(1200);
    const g1 = await num('generation');
    assert(g1 >= 5, 'generation ' + g1 + ' after 1.2 s');
    assert(await page.getByRole('button', { name: 'Pause', exact: true }).count() > 0, 'no Pause button while running');
    await press('Pause');
    const g2 = await num('generation');
    await page.waitForTimeout(600);
    assert(await num('generation') === g2, 'still running after Pause');
  });
  await check('Clear resets; clicking the board adds a cell', async () => {
    await press('Clear');
    assert(await num('generation') === 0 && await num('population') === 0, 'not cleared');
    const box = await page.evaluate(() => {
      const c = document.querySelector('canvas');
      const e = c || [...document.querySelectorAll('body *')].find(e => { const r = e.getBoundingClientRect(); return r.width > 200 && r.height > 150 && e.children.length >= 100; });
      const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height };
    });
    await page.mouse.click(box.x + box.w * 0.5 + 2, box.y + box.h * 0.5 + 2);
    await page.waitForTimeout(200);
    assert(await num('population') === 1, 'population ' + await num('population'));
    assert(page.errors.length === 0, page.errors.join('; '));
  });
  if (b) await b.close();
  if (srv) srv.server.close();
});
finish();
