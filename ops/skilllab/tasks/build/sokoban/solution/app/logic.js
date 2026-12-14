const D = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
const k = (x, y) => `${x},${y}`;

export function createGame(level) {
  const rows = String(level).split('\n');
  const walls = [], goals = [], boxes = [];
  let player = null, players = 0;
  rows.forEach((row, y) => [...row].forEach((c, x) => {
    if (c === '#') walls.push(k(x, y));
    if ('.*+'.includes(c)) goals.push(k(x, y));
    if ('$*'.includes(c)) boxes.push(k(x, y));
    if ('@+'.includes(c)) { player = [x, y]; players++; }
  }));
  if (players !== 1) throw new Error('a level needs exactly one player');
  if (!boxes.length) throw new Error('a level needs boxes');
  if (boxes.length !== goals.length) throw new Error('boxes and goals must be as many');
  return { walls, goals, boxes, player, moves: 0, pushes: 0, won: false, history: [], height: rows.length, width: Math.max(...rows.map(r => r.length)) };
}

export function move(state, dir) {
  if (state.won || !D[dir]) return state;
  const [dx, dy] = D[dir];
  const [x, y] = state.player, nx = x + dx, ny = y + dy;
  const walls = new Set(state.walls), boxes = new Set(state.boxes);
  if (walls.has(k(nx, ny))) return state;
  let pushed = false;
  if (boxes.has(k(nx, ny))) {
    const bx = nx + dx, by = ny + dy;
    if (walls.has(k(bx, by)) || boxes.has(k(bx, by))) return state;
    boxes.delete(k(nx, ny)); boxes.add(k(bx, by)); pushed = true;
  }
  const goals = new Set(state.goals);
  const next = { ...state, boxes: [...boxes], player: [nx, ny], moves: state.moves + 1, pushes: state.pushes + (pushed ? 1 : 0),
    history: [...state.history, { boxes: state.boxes, player: state.player, moves: state.moves, pushes: state.pushes }] };
  next.won = next.boxes.every(b => goals.has(b));
  return next;
}

export function undo(state) {
  if (!state.history.length) return state;
  const prev = state.history[state.history.length - 1];
  return { ...state, ...prev, won: false, history: state.history.slice(0, -1) };
}

export function render(state) {
  const walls = new Set(state.walls), goals = new Set(state.goals), boxes = new Set(state.boxes);
  const out = [];
  for (let y = 0; y < state.height; y++) {
    let row = '';
    for (let x = 0; x < state.width; x++) {
      const p = state.player[0] === x && state.player[1] === y, g = goals.has(k(x, y));
      row += walls.has(k(x, y)) ? '#' : boxes.has(k(x, y)) ? (g ? '*' : '$') : p ? (g ? '+' : '@') : g ? '.' : ' ';
    }
    out.push(row.replace(/ +$/, ''));
  }
  return out;
}
