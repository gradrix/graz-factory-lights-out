export function createGame({ rows = 6, cols = 7 } = {}) {
  return { board: Array.from({ length: rows }, () => Array(cols).fill(0)), turn: 1, winner: 0, draw: false, line: [] };
}
function four(board, r, c, p) {
  const R = board.length, C = board[0].length;
  for (const [dr, dc] of [[0, 1], [1, 0], [1, 1], [1, -1]]) {
    let cells = [[r, c]];
    for (const s of [1, -1]) {
      let i = r + dr * s, j = c + dc * s;
      while (i >= 0 && j >= 0 && i < R && j < C && board[i][j] === p) { cells.push([i, j]); i += dr * s; j += dc * s; }
    }
    if (cells.length >= 4) return cells.sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, 4);
  }
  return null;
}
export function drop(state, col) {
  if (state.winner || state.draw || !Number.isInteger(col) || col < 0 || col >= state.board[0].length) return state;
  let row = -1;
  for (let r = state.board.length - 1; r >= 0; r--) if (!state.board[r][col]) { row = r; break; }
  if (row < 0) return state;
  const board = state.board.map(r => [...r]);
  board[row][col] = state.turn;
  const line = four(board, row, col, state.turn);
  return { board, turn: 3 - state.turn, winner: line ? state.turn : 0, draw: !line && board[0].every(Boolean), line: line || [] };
}
