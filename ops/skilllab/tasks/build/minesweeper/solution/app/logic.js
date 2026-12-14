function rng(seed) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const around = (s, x, y) => {
  const out = [];
  for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
    const nx = x + dx, ny = y + dy;
    if ((dx || dy) && nx >= 0 && ny >= 0 && nx < s.width && ny < s.height) out.push([nx, ny]);
  }
  return out;
};
const inside = (s, x, y) => Number.isInteger(x) && Number.isInteger(y) && x >= 0 && y >= 0 && x < s.width && y < s.height;
const k = (x, y) => `${x},${y}`;

export function createGame({ width = 9, height = 9, mines = 10, seed = 1, layout } = {}) {
  const s = { width, height, mines: layout ? layout.length : mines, seed, mine: [], open: [], flag: [], status: layout ? 'playing' : 'ready' };
  if (layout) s.mine = layout.map(([x, y]) => k(x, y));
  return s;
}

function place(s, x, y) {
  const banned = new Set([k(x, y), ...around(s, x, y).map(([a, b]) => k(a, b))]);
  const free = [];
  for (let j = 0; j < s.height; j++) for (let i = 0; i < s.width; i++) if (!banned.has(k(i, j))) free.push(k(i, j));
  const r = rng(s.seed);
  for (let i = free.length - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [free[i], free[j]] = [free[j], free[i]]; }
  return free.slice(0, Math.min(s.mines, free.length));
}

const count = (s, mines, x, y) => around(s, x, y).filter(([a, b]) => mines.has(k(a, b))).length;

export function reveal(state, x, y) {
  if (!inside(state, x, y) || state.status === 'won' || state.status === 'lost') return state;
  if (state.flag.includes(k(x, y)) || state.open.includes(k(x, y))) return state;
  const s = { ...state, mine: [...state.mine], open: [...state.open], flag: [...state.flag] };
  if (s.status === 'ready') { s.mine = place(s, x, y); s.status = 'playing'; }
  const mines = new Set(s.mine);
  if (mines.has(k(x, y))) return { ...s, open: [...s.open, k(x, y)], status: 'lost' };
  const open = new Set(s.open), flags = new Set(s.flag), todo = [[x, y]];
  while (todo.length) {
    const [a, b] = todo.pop();
    if (open.has(k(a, b)) || flags.has(k(a, b))) continue;
    open.add(k(a, b));
    if (count(s, mines, a, b) === 0) for (const c of around(s, a, b)) if (!open.has(k(...c))) todo.push(c);
  }
  s.open = [...open];
  if (s.open.length === s.width * s.height - mines.size) s.status = 'won';
  return s;
}

export function toggleFlag(state, x, y) {
  if (!inside(state, x, y) || state.status === 'won' || state.status === 'lost' || state.open.includes(k(x, y))) return state;
  const flag = state.flag.includes(k(x, y)) ? state.flag.filter(f => f !== k(x, y)) : [...state.flag, k(x, y)];
  return { ...state, flag };
}

export function view(s) {
  const mines = new Set(s.mine), open = new Set(s.open), flags = new Set(s.flag);
  return Array.from({ length: s.height }, (_, y) => Array.from({ length: s.width }, (_, x) => {
    if (flags.has(k(x, y))) return 'flag';
    if (s.status === 'lost' && mines.has(k(x, y))) return 'mine';
    if (open.has(k(x, y))) return String(count(s, mines, x, y));
    return 'hidden';
  }));
}

export const mineCells = s => s.mine.map(c => c.split(',').map(Number));
