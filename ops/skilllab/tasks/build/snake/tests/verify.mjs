// Hidden checks of the Snake task: rules through logic.js, then the page in headless Chromium.
import fs from 'node:fs';
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const APP = '/workspace/app';
const G = await load(`${APP}/logic.js`);
const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const on = (s, cell) => s.snake.some(c => eq(c, cell));
// Steer the head to the food, never into a wall or the body (the tail cell excepted).
function toward(s) {
  const [hx, hy] = s.snake[0], [fx, fy] = s.food;
  const D = { right: [1, 0], left: [-1, 0], down: [0, 1], up: [0, -1] };
  const opposite = { up: "down", down: "up", left: "right", right: "left" };
  const body = s.snake.slice(0, -1).map(c => c.join());
  const score = d => Math.abs(hx + D[d][0] - fx) + Math.abs(hy + D[d][1] - fy);
  const safe = Object.keys(D).filter(d => d !== opposite[s.dir]).filter(d => {
    const x = hx + D[d][0], y = hy + D[d][1];
    return x >= 0 && y >= 0 && x < s.width && y < s.height && !body.includes(`${x},${y}`);
  });
  return safe.sort((a, b) => score(a) - score(b))[0] || s.dir;
}

function eat(s, n) {
  for (let i = 0; i < 2000 && s.score < n && !s.over; i++) s = G.step(s, toward(s));
  return s;
}

await group('api', async () => {
  await check('exports createGame and step', () => assert(G && typeof G.createGame === 'function' && typeof G.step === 'function'));
  await check('new game: length 3, centred, moving right', () => {
    const s = G.createGame();
    assert(eq(s.snake, [[10, 10], [9, 10], [8, 10]]) && s.dir === 'right' && s.score === 0 && s.over === false, JSON.stringify(s.snake));
    const t = G.createGame({ width: 9, height: 7 });
    assert(eq(t.snake[0], [4, 3]) && t.width === 9 && t.height === 7, JSON.stringify(t.snake));
  });
  await check('food starts on a free cell inside the board', () => {
    for (let seed = 1; seed <= 30; seed++) {
      const s = G.createGame({ seed });
      const [x, y] = s.food;
      assert(x >= 0 && x < 20 && y >= 0 && y < 20 && !on(s, s.food), `seed ${seed}: ${s.food}`);
    }
  });
  await check('step does not change the state it was given', () => {
    const s = G.createGame();
    const copy = JSON.stringify(s);
    G.step(s, 'up'); G.step(s); eat(s, 1);
    assert(JSON.stringify(s) === copy);
  });
});

await group('moving', async () => {
  await check('moves one cell per step and keeps its length', () => {
    const s = G.step(G.createGame({ seed: 2 }));
    assert(eq(s.snake, [[11, 10], [10, 10], [9, 10]]), JSON.stringify(s.snake));
  });
  await check('turns', () => {
    const s = G.step(G.createGame({ seed: 2 }), 'up');
    assert(eq(s.snake[0], [10, 9]) && s.dir === 'up', JSON.stringify(s.snake));
  });
  await check('ignores reversing', () => {
    const s = G.step(G.createGame({ seed: 2 }), 'left');
    assert(eq(s.snake[0], [11, 10]) && s.dir === 'right', JSON.stringify(s.snake));
  });
  await check('hitting a wall ends the game', () => {
    let s = G.createGame({ seed: 2 });
    s = { ...s, food: [0, 0] };
    for (let i = 0; i < 12 && !s.over; i++) s = G.step(s, 'right');
    assert(s.over === true, 'not over after leaving the board');
  });
  await check('a finished game does not change', () => {
    let s = G.createGame({ seed: 2 });
    s = { ...s, food: [0, 0] };
    for (let i = 0; i < 12 && !s.over; i++) s = G.step(s, 'right');
    const t = G.step(G.step(s, 'up'), 'up');
    assert(t.over === true && eq(t.snake, s.snake) && t.score === s.score);
  });
});

await group('eating', async () => {
  await check('eating grows by one and scores', () => {
    let s = G.createGame({ seed: 3 });
    const [fx, fy] = [s.snake[0][0] + 1, s.snake[0][1]];
    s = G.step({ ...s, food: [fx, fy] });
    assert(s.score === 1 && s.snake.length === 4 && eq(s.snake[0], [fx, fy]), JSON.stringify(s.snake));
    assert(!eq(s.food, [fx, fy]) && !on(s, s.food), 'new food on the snake');
  });
  await check('many meals keep food off the snake', () => {
    let s = G.createGame({ seed: 4 });
    for (let k = 1; k <= 8; k++) { s = eat(s, k); assert(!s.over && s.score === k && s.snake.length === 3 + k, `meal ${k}`); assert(!on(s, s.food), 'food on snake'); }
  });
  await check('same seed and moves give the same game', () => {
    const a = eat(G.createGame({ seed: 5 }), 5), b = eat(G.createGame({ seed: 5 }), 5);
    assert(eq(a.snake, b.snake) && eq(a.food, b.food));
  });
  await check('different seeds place food differently', () => {
    const foods = new Set([1, 2, 3, 4, 5, 6].map(seed => JSON.stringify(G.createGame({ seed }).food)));
    assert(foods.size >= 2);
  });
});

await group('body', async () => {
  // A snake of length 5 curled so the head turns into its own body.
  const curled = (tailMoves) => ({ ...G.createGame({ seed: 1 }), snake: [[5, 5], [5, 6], [6, 6], [6, 5], [6, 4]].slice(0, tailMoves), dir: 'up', food: [0, 0] });
  await check('running into the body ends the game', () => {
    const s = G.step(curled(5), 'right');
    assert(s.over === true, 'head moved into the body at [6,5]');
  });
  await check('moving into the cell the tail leaves is allowed', () => {
    const s = G.step(curled(4), 'right');
    assert(s.over === false && eq(s.snake[0], [6, 5]), JSON.stringify(s.snake));
  });
  await check('filling the board ends the game', () => {
    let s = G.createGame({ width: 4, height: 1, seed: 1 });
    for (let i = 0; i < 3 && !s.over; i++) s = G.step(s, 'right');
    assert(s.over === true, JSON.stringify(s));
  });
});

await gamePage(APP, ['ArrowUp', 'ArrowLeft', 'ArrowDown', 'ArrowRight']);
await group('page', async () => {
  await check('index.html uses logic.js', () => /logic\.js/.test(fs.readFileSync(`${APP}/index.html`, 'utf8') + fs.readdirSync(APP).filter(f => f.endsWith('.js') && f !== 'logic.js').map(f => fs.readFileSync(`${APP}/${f}`, 'utf8')).join('')));
});
finish();
