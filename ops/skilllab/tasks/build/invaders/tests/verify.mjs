// Hidden checks of the Space Invaders task: rules through logic.js, then the page in headless Chromium.
import fs from 'node:fs';
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const APP = '/workspace/app';
const G = await load(`${APP}/logic.js`);
const run = (s, n, input = {}) => { for (let i = 0; i < n; i++) s = G.step(s, typeof input === 'function' ? input(s, i) : input); return s; };
const alive = s => s.invaders.filter(v => v.alive);
const POINTS = [30, 20, 20, 10, 10];

await group('api', async () => {
  await check('exports createGame and step', () => assert(G && typeof G.createGame === 'function' && typeof G.step === 'function'));
  await check('new game: counters and cannon', () => {
    const s = G.createGame();
    assert(s.player.x === 30 && s.score === 0 && s.lives === 3 && s.wave === 1 && s.over === false && s.tick === 0 && s.dir === 1, JSON.stringify({ ...s, invaders: undefined }));
    assert(s.bullet === null && Array.isArray(s.bombs) && s.bombs.length === 0, 'bullet/bombs');
  });
  await check('formation: 5 rows x 8 columns at the starting positions', () => {
    const s = G.createGame();
    assert(s.invaders.length === 40 && alive(s).length === 40, 'count');
    for (const v of s.invaders) assert(v.x === 6 + 5 * v.col && v.y === 3 + 3 * v.row, JSON.stringify(v));
  });
  await check('step does not change the state it was given', () => {
    const s = G.createGame();
    const copy = JSON.stringify(s);
    run(s, 5, { left: true, fire: true });
    G.step(s, { right: true, fire: true });
    assert(JSON.stringify(s) === copy);
  });
});

await group('cannon', async () => {
  await check('moves one column per tick', () => assert(G.step(G.createGame(), { left: true }).player.x === 29 && G.step(G.createGame(), { right: true }).player.x === 31));
  await check('stays within 1-58', () => {
    assert(run(G.createGame(), 40, { left: true }).player.x === 1, 'left');
    assert(run(G.createGame(), 40, { right: true }).player.x === 58, 'right');
  });
});

await group('shooting', async () => {
  await check('fire creates a bullet above the cannon', () => {
    const b = G.step(G.createGame(), { fire: true }).bullet;
    assert(b && b.x === 30 && b.y === 36, JSON.stringify(b));
  });
  await check('only one bullet: firing again moves it up', () => {
    const b = run(G.createGame(), 3, { fire: true }).bullet;
    assert(b && b.x === 30 && b.y === 34, JSON.stringify(b));
  });
  await check('a bullet that misses leaves the field', () => {
    let s = run(G.createGame(), 29, { left: true });
    s = G.step(s, { fire: true });
    s = run(s, 38);
    assert(s.bullet === null && s.score === 0, JSON.stringify(s.bullet));
  });
  await check('a hit destroys one invader and scores its row', () => {
    let s = G.createGame();
    for (let i = 0; i < 400 && s.score === 0; i++) s = G.step(s, { fire: true });
    const dead = s.invaders.filter(v => !v.alive);
    assert(dead.length === 1, `${dead.length} destroyed`);
    assert(s.score === POINTS[dead[0].row], `score ${s.score} for row ${dead[0].row}`);
    assert(s.bullet === null || s.bullet.y >= 30, 'bullet should disappear on a hit');
  });
  await check('row points: top row 30, middle rows 20', () => {
    // Leave only one invader alive per test and shoot until it is destroyed.
    for (const row of [0, 2]) {
      let s = G.createGame();
      s = { ...s, invaders: s.invaders.map(v => ({ ...v, alive: v.row === row && v.col === 4 })) };
      for (let i = 0; i < 600 && s.score === 0; i++) {
        const target = s.invaders.find(v => v.alive);
        if (!target) break;
        const want = target.x + 1;
        s = G.step(s, { left: s.player.x > want, right: s.player.x < want, fire: true });
      }
      assert(s.score === POINTS[row], `row ${row}: score ${s.score}`);
    }
  });
});

await group('invaders', async () => {
  await check('first move at tick 4, one column right', () => {
    const s0 = G.createGame();
    const s3 = run(s0, 3), s4 = run(s0, 4);
    assert(s3.invaders.every((v, i) => v.x === s0.invaders[i].x), 'moved before tick 4');
    assert(s4.invaders.every((v, i) => v.x === s0.invaders[i].x + 1 && v.y === s0.invaders[i].y), 'did not move right at tick 4');
  });
  await check('at the edge they move down and turn (tick 68)', () => {
    let s = G.createGame();
    const y0 = s.invaders[0].y;
    let at = null;
    for (let i = 0; i < 120 && at === null; i++) { s = G.step(s, {}); if (s.invaders[0].y !== y0) at = s.tick; }
    assert(at === 68, `first move down at tick ${at}`);
    assert(s.dir === -1 && Math.max(...alive(s).map(v => v.x)) + 2 === 59, `dir ${s.dir}`);
  });
  await check('wave 2 moves every 3 ticks', () => {
    const s0 = { ...G.createGame(), wave: 2 };
    assert(run(s0, 2).invaders[0].x === 6 && run(s0, 3).invaders[0].x === 7);
  });
  await check('invaders reaching row 37 end the game', () => {
    const s = G.createGame();
    const low = { ...s, invaders: s.invaders.map(v => ({ ...v, y: v.y + 21 })) };
    assert(G.step(low, {}).over === true);
  });
  await check('clearing the wave starts the next one', () => {
    const s = G.createGame();
    const cleared = { ...s, invaders: s.invaders.map(v => ({ ...v, alive: false })), dir: -1 };
    const n = G.step(cleared, {});
    assert(n.wave === 2 && alive(n).length === 40 && n.dir === 1 && n.bullet === null && n.bombs.length === 0, `wave ${n.wave}`);
    assert(n.invaders.every(v => v.x === 6 + 5 * v.col && v.y === 3 + 3 * v.row), 'positions');
  });
});

await group('bombs', async () => {
  await check('tick 30: a bomb from the nearest column, lowest invader', () => {
    const s = run(G.createGame(), 30);
    assert(s.bombs.length === 1 && s.bombs[0].x === 29 && s.bombs[0].y === 17, JSON.stringify(s.bombs));
  });
  await check('a bomb that reaches the cannon costs a life and clears bombs', () => {
    const s = run(G.createGame(), 55);
    assert(s.lives === 2, `lives ${s.lives}`);
  });
  await check('moving away avoids the bomb', () => {
    const s = run(G.createGame(), 55, (st, i) => ({ right: i >= 30 && i < 40 }));
    assert(s.lives === 3, `lives ${s.lives}`);
  });
  await check('no lives left ends the game, and it stays ended', () => {
    const s = G.createGame();
    const last = { ...s, lives: 1, bombs: [{ x: 30, y: 36 }] };
    const n = G.step(last, {});
    assert(n.lives === 0 && n.over === true, `lives ${n.lives} over ${n.over}`);
    const m = run(n, 5, { left: true, fire: true });
    assert(m.over === true && m.player.x === n.player.x && m.tick === n.tick, 'changed after game over');
  });
});

await gamePage(APP, ['ArrowLeft', 'ArrowLeft', 'Space', 'ArrowRight', 'Space', 'ArrowRight']);
await group('page', async () => {
  await check('index.html uses logic.js', () => /logic\.js/.test(fs.readFileSync(`${APP}/index.html`, 'utf8') + fs.readdirSync(APP).filter(f => f.endsWith('.js') && f !== 'logic.js').map(f => fs.readFileSync(`${APP}/${f}`, 'utf8')).join('')));
});
finish();
