const D = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
const OPP = { up: 'down', down: 'up', left: 'right', right: 'left' };
function next(seed) { let t = (seed + 0x6d2b79f5) >>> 0; const s = t; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return [s, ((t ^ (t >>> 14)) >>> 0) / 4294967296]; }
function place(s) {
  const taken = new Set(s.snake.map(c => c.join()));
  const free = [];
  for (let y = 0; y < s.height; y++) for (let x = 0; x < s.width; x++) if (!taken.has(`${x},${y}`)) free.push([x, y]);
  if (!free.length) return { ...s, food: null, over: true };
  const [rng, r] = next(s.rng);
  return { ...s, rng, food: free[Math.floor(r * free.length)] };
}
export function createGame({ seed = 1, width = 20, height = 20 } = {}) {
  const hx = Math.floor(width / 2), hy = Math.floor(height / 2);
  return place({ snake: [[hx, hy], [hx - 1, hy], [hx - 2, hy]], dir: 'right', score: 0, over: false, width, height, rng: seed * 2654435761 >>> 0 });
}
export function step(s, direction) {
  if (s.over) return s;
  const dir = direction && D[direction] && direction !== OPP[s.dir] ? direction : s.dir;
  const [hx, hy] = s.snake[0];
  const head = [hx + D[dir][0], hy + D[dir][1]];
  const eats = s.food && head[0] === s.food[0] && head[1] === s.food[1];
  const body = eats ? s.snake : s.snake.slice(0, -1);
  if (head[0] < 0 || head[1] < 0 || head[0] >= s.width || head[1] >= s.height || body.some(c => c[0] === head[0] && c[1] === head[1]))
    return { ...s, dir, over: true };
  const out = { ...s, dir, snake: [head, ...body] };
  return eats ? place({ ...out, score: s.score + 1 }) : out;
}
