// Hidden checks of the Connect Four task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const G = await load('/workspace/app/logic.js');
const S = JSON.stringify;
const play = (cols, s = G.createGame()) => { for (const c of cols) s = G.drop(s, c); return s; };
const key = cells => cells.map(c => c.join(',')).sort().join(' ');

await group('api', async () => {
  await check('exports createGame and drop', () => assert(G && typeof G.createGame === 'function' && typeof G.drop === 'function'));
  await check('a new game: empty 6x7, player 1 to move', () => {
    const s = G.createGame();
    assert(s.board.length === 6 && s.board.every(r => r.length === 7 && r.every(v => v === 0)), S(s.board));
    assert(s.turn === 1 && s.winner === 0 && s.draw === false && S(s.line) === '[]');
    const t = G.createGame({ rows: 4, cols: 5 });
    assert(t.board.length === 4 && t.board[0].length === 5);
  });
  await check('drop does not change the state it was given', () => {
    const s = G.createGame(); const copy = S(s);
    G.drop(s, 3); play([3, 3, 4], s);
    assert(S(s) === copy);
  });
});

await group('dropping', async () => {
  await check('discs fall to the bottom and stack; players alternate', () => {
    const s = play([3, 3, 4]);
    assert(s.board[5][3] === 1 && s.board[4][3] === 2 && s.board[5][4] === 1 && s.turn === 2, S(s.board));
  });
  await check('a full column is ignored', () => {
    const s = play([0, 0, 0, 0, 0, 0]);
    assert(S(G.drop(s, 0)) === S(s) && s.turn === 1, S(s));
  });
  await check('columns outside the board are ignored', () => {
    const s = play([2]);
    assert(S(G.drop(s, -1)) === S(s) && S(G.drop(s, 7)) === S(s) && S(G.drop(s, 1.5)) === S(s));
  });
});

await group('winning', async () => {
  await check('four in a row horizontally', () => {
    const s = play([0, 0, 1, 1, 2, 2, 3]);
    assert(s.winner === 1 && key(s.line) === key([[5, 0], [5, 1], [5, 2], [5, 3]]), S(s.line));
  });
  await check('four vertically, for player 2', () => {
    const s = play([0, 1, 0, 1, 0, 1, 6, 1]);
    assert(s.winner === 2 && key(s.line) === key([[5, 1], [4, 1], [3, 1], [2, 1]]), S(s.line));
  });
  await check('diagonal up to the right', () => {
    const s = play([0, 1, 1, 2, 2, 3, 2, 3, 3, 6, 3]);
    assert(s.winner === 1 && key(s.line) === key([[5, 0], [4, 1], [3, 2], [2, 3]]), S(s.board) + S(s.line));
  });
  await check('diagonal up to the left', () => {
    const s = play([6, 5, 5, 4, 4, 3, 4, 3, 3, 0, 3]);
    assert(s.winner === 1 && key(s.line) === key([[5, 6], [4, 5], [3, 4], [2, 3]]), S(s.board) + S(s.line));
  });
  await check('three in a row does not win; nothing moves after a win', () => {
    const s3 = play([0, 0, 1, 1, 2, 2]);
    assert(s3.winner === 0, 'three should not win');
    const s = play([3], s3);
    assert(S(G.drop(s, 5)) === S(s));
  });
});

await group('draw', async () => {
  await check('a full board without four is a draw', () => {
    // Columns filled in a pattern that never makes four.
    const order = [0, 1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 2, 3, 2, 3, 2, 3, 3, 2, 3, 2, 3, 2, 4, 5, 4, 5, 4, 5, 5, 4, 5, 4, 5, 4, 6, 6, 6, 6, 6, 6];
    const s = play(order);
    assert(s.winner === 0 && s.draw === true && s.board.every(r => r.every(Boolean)), S(s.board));
    assert(S(G.drop(s, 0)) === S(s));
  });
  await check('a small board', () => {
    const s = play([0, 1, 0, 1, 0, 1, 0], G.createGame({ rows: 4, cols: 4 }));
    assert(s.winner === 1, S(s));
  });
});

await gamePage('/workspace/app', ['4', '4', '5', '3', '6'], { minCells: 42 });
finish();
