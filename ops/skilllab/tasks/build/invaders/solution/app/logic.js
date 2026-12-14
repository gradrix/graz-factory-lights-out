const POINTS = [30, 20, 20, 10, 10];
const formation = () => {
  const out = [];
  for (let row = 0; row < 5; row++) for (let col = 0; col < 8; col++) out.push({ row, col, x: 6 + 5 * col, y: 3 + 3 * row, alive: true });
  return out;
};
export function createGame() {
  return { player: { x: 30 }, invaders: formation(), bullet: null, bombs: [], dir: 1, tick: 0, score: 0, lives: 3, wave: 1, over: false };
}
function hit(s) {
  if (!s.bullet) return;
  const { x, y } = s.bullet;
  const v = s.invaders.find(v => v.alive && x >= v.x && x <= v.x + 2 && y >= v.y && y <= v.y + 1);
  if (v) { v.alive = false; s.score += POINTS[v.row]; s.bullet = null; }
}
export function step(state, input = {}) {
  if (state.over) return state;
  const s = { ...state, player: { ...state.player }, invaders: state.invaders.map(v => ({ ...v })),
    bullet: state.bullet && { ...state.bullet }, bombs: state.bombs.map(b => ({ ...b })) };
  s.tick += 1;
  if (input.left) s.player.x -= 1;
  if (input.right) s.player.x += 1;
  s.player.x = Math.max(1, Math.min(58, s.player.x));
  if (input.fire && !s.bullet) s.bullet = { x: s.player.x, y: 36 };
  else if (s.bullet) { s.bullet.y -= 1; if (s.bullet.y < 0) s.bullet = null; }
  hit(s);
  if (s.tick % Math.max(1, 5 - s.wave) === 0) {
    const live = s.invaders.filter(v => v.alive);
    if (live.some(v => v.x + s.dir < 0 || v.x + s.dir + 2 > 59)) { s.invaders.forEach(v => { v.y += 1; }); s.dir = -s.dir; }
    else s.invaders.forEach(v => { v.x += s.dir; });
    hit(s);
  }
  s.bombs.forEach(b => { b.y += 1; });
  if (s.bombs.some(b => b.y === 37 && Math.abs(b.x - s.player.x) <= 1)) { s.lives -= 1; s.bombs = []; }
  s.bombs = s.bombs.filter(b => b.y <= 39);
  if (s.tick % 30 === 0) {
    const live = s.invaders.filter(v => v.alive);
    if (live.length) {
      const best = live.reduce((a, v) => { const d = Math.abs(v.x + 1 - s.player.x), da = Math.abs(a.x + 1 - s.player.x); return d < da || (d === da && v.x < a.x) ? v : a; });
      const shooter = live.filter(v => v.x === best.x).reduce((a, v) => (v.y > a.y ? v : a));
      s.bombs.push({ x: shooter.x + 1, y: shooter.y + 2 });
    }
  }
  if (s.lives <= 0 || s.invaders.some(v => v.alive && v.y + 1 >= 37)) s.over = true;
  if (!s.over && s.invaders.every(v => !v.alive)) Object.assign(s, { wave: s.wave + 1, invaders: formation(), dir: 1, bullet: null, bombs: [] });
  return s;
}
