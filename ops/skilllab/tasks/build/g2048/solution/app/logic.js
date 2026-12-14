function next(seed) {
  let t = (seed + 0x6d2b79f5) >>> 0; const s = t;
  t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return [s, ((t ^ (t >>> 14)) >>> 0) / 4294967296];
}
function spawn(state) {
  const empty = [];
  state.board.forEach((row, y) => row.forEach((v, x) => { if (!v) empty.push([x, y]); }));
  if (!empty.length) return state;
  let [r1, a] = next(state.rng); let [r2, b] = next(r1);
  const [x, y] = empty[Math.floor(a * empty.length)];
  const board = state.board.map(r => [...r]);
  board[y][x] = b < 0.9 ? 2 : 4;
  return { ...state, board, rng: r2 };
}
function slide(line) {
  const tiles = line.filter(Boolean), out = [];
  let gained = 0;
  for (let i = 0; i < tiles.length; i++) {
    if (tiles[i] === tiles[i + 1]) { out.push(tiles[i] * 2); gained += tiles[i] * 2; i++; }
    else out.push(tiles[i]);
  }
  while (out.length < line.length) out.push(0);
  return [out, gained];
}
const transpose = b => b[0].map((_, i) => b.map(r => r[i]));
function shift(board, dir) {
  let b = board.map(r => [...r]);
  if (dir === 'up' || dir === 'down') b = transpose(b);
  if (dir === 'right' || dir === 'down') b = b.map(r => r.reverse());
  let gained = 0;
  b = b.map(r => { const [o, g] = slide(r); gained += g; return o; });
  if (dir === 'right' || dir === 'down') b = b.map(r => r.reverse());
  if (dir === 'up' || dir === 'down') b = transpose(b);
  return [b, gained];
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const stuck = board => ['left', 'right', 'up', 'down'].every(d => same(shift(board, d)[0], board));

export function createGame({ seed = 1, board } = {}) {
  let s = { board: board ? board.map(r => [...r]) : Array.from({ length: 4 }, () => [0, 0, 0, 0]), score: 0, won: false, over: false, rng: seed >>> 0 };
  if (!board) s = spawn(spawn(s));
  s.won = s.board.flat().some(v => v >= 2048);
  s.over = stuck(s.board);
  return s;
}

export function move(state, dir) {
  if (state.over || !['left', 'right', 'up', 'down'].includes(dir)) return state;
  const [board, gained] = shift(state.board, dir);
  if (same(board, state.board)) return state;
  const s = spawn({ ...state, board, score: state.score + gained });
  return { ...s, won: s.won || s.board.flat().some(v => v >= 2048), over: stuck(s.board) };
}
