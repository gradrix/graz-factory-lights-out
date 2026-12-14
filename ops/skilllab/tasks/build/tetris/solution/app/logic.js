const SHAPES = {
  I: [[0, 0], [0, 1], [0, 2], [0, 3]], O: [[0, 0], [0, 1], [1, 0], [1, 1]], T: [[0, 0], [0, 1], [0, 2], [1, 1]],
  S: [[0, 1], [0, 2], [1, 0], [1, 1]], Z: [[0, 0], [0, 1], [1, 1], [1, 2]], J: [[0, 0], [1, 0], [1, 1], [1, 2]],
  L: [[0, 2], [1, 0], [1, 1], [1, 2]],
};
const TYPES = Object.keys(SHAPES);
const SCORES = [0, 100, 300, 500, 800];

function rng(seed) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
function bag(seed, n) {
  const r = rng(seed * 7919 + n);
  const b = [...TYPES];
  for (let i = b.length - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [b[i], b[j]] = [b[j], b[i]]; }
  return b;
}
const typeAt = (seed, i) => bag(seed, Math.floor(i / 7))[i % 7];

// Rotation about the centre of the piece's own box: SRS-like box size 4 for I, 2 for O, 3 otherwise.
export function cells(piece) {
  const size = piece.type === 'I' ? 4 : piece.type === 'O' ? 2 : 3;
  return SHAPES[piece.type].map(([r, c]) => {
    for (let k = 0; k < ((piece.rotation % 4) + 4) % 4; k++) [r, c] = [c, size - 1 - r];
    return [r + piece.y, c + piece.x];
  });
}
function fits(board, piece) {
  return cells(piece).every(([r, c]) => r >= 0 && r < 20 && c >= 0 && c < 10 && !board[r][c]);
}
function spawn(type) { return { type, x: type === 'O' ? 4 : 3, y: 0, rotation: 0 }; }

export function createGame({ seed = 1, board } = {}) {
  const b = board ? board.map(row => [...row]) : Array.from({ length: 20 }, () => Array(10).fill(0));
  const piece = spawn(typeAt(seed, 0));
  return { board: b, piece, next: typeAt(seed, 1), seed, count: 1, score: 0, lines: 0, over: !fits(b, piece) };
}

function lock(s, piece) {
  let board = s.board.map(row => [...row]);
  for (const [r, c] of cells(piece)) board[r][c] = TYPES.indexOf(piece.type) + 1;
  const kept = board.filter(row => row.some(v => !v));
  const removed = 20 - kept.length;
  board = [...Array.from({ length: removed }, () => Array(10).fill(0)), ...kept];
  const next = spawn(s.next);
  return { ...s, board, piece: next, next: typeAt(s.seed, s.count + 1), count: s.count + 1,
    score: s.score + SCORES[removed], lines: s.lines + removed, over: !fits(board, next) };
}

export function step(s, action) {
  if (s.over) return s;
  const p = s.piece;
  const move = q => (fits(s.board, q) ? { ...s, piece: q } : s);
  switch (action) {
    case 'left': return move({ ...p, x: p.x - 1 });
    case 'right': return move({ ...p, x: p.x + 1 });
    case 'rotate': return move({ ...p, rotation: (p.rotation + 1) % 4 });
    case 'down': case 'tick': {
      const q = { ...p, y: p.y + 1 };
      return fits(s.board, q) ? { ...s, piece: q } : lock(s, p);
    }
    case 'drop': {
      let q = p;
      while (fits(s.board, { ...q, y: q.y + 1 })) q = { ...q, y: q.y + 1 };
      return lock(s, q);
    }
    default: return s;
  }
}
