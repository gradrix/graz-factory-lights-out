function rng(seed) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
export function createGame({ seed = 1, pairs = 8 } = {}) {
  const cards = [];
  for (let v = 0; v < pairs; v++) cards.push(v, v);
  const r = rng(seed);
  for (let i = cards.length - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [cards[i], cards[j]] = [cards[j], cards[i]]; }
  return { cards, up: [], matched: [], moves: 0, found: 0, won: false };
}
export function flip(state, index) {
  if (state.won || !Number.isInteger(index) || index < 0 || index >= state.cards.length) return state;
  let up = state.up;
  if (up.length === 2) up = [];  // a pair that did not match turns back down first
  if (up.includes(index) || state.matched.includes(index)) return up === state.up ? state : { ...state, up };
  up = [...up, index];
  let { matched, moves, found } = state;
  if (up.length === 2) {
    moves++;
    if (state.cards[up[0]] === state.cards[up[1]]) { matched = [...matched, ...up]; found++; up = []; }
  }
  return { ...state, up, matched, moves, found, won: matched.length === state.cards.length };
}
export const view = s => s.cards.map((v, i) => (s.up.includes(i) || s.matched.includes(i) ? v : null));
export const values = s => [...s.cards];
