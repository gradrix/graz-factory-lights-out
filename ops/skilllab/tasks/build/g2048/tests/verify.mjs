// Hidden checks of the 2048 task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const G = await load('/workspace/app/logic.js');
const S = JSON.stringify;
const E = [0, 0, 0, 0];
const tiles = b => b.flat().filter(Boolean).length;
// After a move: the board equals `want` except one cell that was empty in `want` and now holds 2 or 4.
function spawned(board, want) {
  const diff = [];
  for (let y = 0; y < 4; y++) for (let x = 0; x < 4; x++) if (board[y][x] !== want[y][x]) diff.push([x, y]);
  assert(diff.length === 1, `expected the moved board plus one new tile, got ${S(board)} for ${S(want)}`);
  const [x, y] = diff[0];
  assert(want[y][x] === 0 && [2, 4].includes(board[y][x]), `new tile ${board[y][x]} at a cell holding ${want[y][x]}`);
}
const game = board => G.createGame({ board, seed: 5 });

await group('api', async () => {
  await check('exports createGame and move', () => assert(G && typeof G.createGame === 'function' && typeof G.move === 'function'));
  await check('a new game has two tiles of 2 or 4 and score 0', () => {
    for (let seed = 1; seed <= 20; seed++) {
      const s = G.createGame({ seed });
      assert(s.board.length === 4 && s.board.every(r => r.length === 4) && tiles(s.board) === 2, S(s.board));
      assert(s.board.flat().filter(Boolean).every(v => v === 2 || v === 4) && s.score === 0 && !s.won && !s.over);
    }
  });
  await check('a given board is used as it is', () => {
    const b = [[2, 0, 0, 0], E, E, [0, 0, 0, 4]];
    assert(S(game(b).board) === S(b));
  });
  await check('move does not change the state it was given', () => {
    const s = game([[2, 2, 0, 0], E, E, E]); const copy = S(s);
    G.move(s, 'left'); G.move(s, 'down');
    assert(S(s) === copy);
  });
});

await group('sliding', async () => {
  await check('left, right, up, down slide tiles to the edge', () => {
    const b = [[0, 2, 0, 0], E, [0, 0, 8, 0], E];
    spawned(G.move(game(b), 'left').board, [[2, 0, 0, 0], E, [8, 0, 0, 0], E]);
    spawned(G.move(game(b), 'right').board, [[0, 0, 0, 2], E, [0, 0, 0, 8], E]);
    spawned(G.move(game(b), 'up').board, [[0, 2, 8, 0], E, E, E]);
    spawned(G.move(game(b), 'down').board, [E, E, E, [0, 2, 8, 0]]);
  });
  await check('a move that changes nothing returns the same state', () => {
    const s = game([[2, 4, 0, 0], [8, 0, 0, 0], E, E]);
    assert(S(G.move(s, 'left')) === S(s) && S(G.move(s, 'up')) === S(s));
  });
});

await group('merging', async () => {
  await check('equal tiles merge and score their value', () => {
    const s = G.move(game([[2, 2, 0, 0], [4, 0, 4, 0], E, E]), 'left');
    spawned(s.board, [[4, 0, 0, 0], [8, 0, 0, 0], E, E]);
    assert(s.score === 12, 'score ' + s.score);
  });
  await check('a merged tile does not merge again', () => {
    spawned(G.move(game([[4, 2, 2, 0], E, E, E]), 'left').board, [[4, 4, 0, 0], E, E, E]);
    spawned(G.move(game([[2, 2, 4, 0], E, E, E]), 'left').board, [[4, 4, 0, 0], E, E, E]);
  });
  await check('three and four in a row merge from the moving side', () => {
    spawned(G.move(game([[2, 2, 2, 0], E, E, E]), 'left').board, [[4, 2, 0, 0], E, E, E]);
    spawned(G.move(game([[2, 2, 2, 0], E, E, E]), 'right').board, [[0, 0, 2, 4], E, E, E]);
    spawned(G.move(game([[2, 2, 2, 2], E, E, E]), 'left').board, [[4, 4, 0, 0], E, E, E]);
    spawned(G.move(game([[2, 0, 0, 0], [2, 0, 0, 0], [2, 0, 0, 0], E]), 'down').board, [E, E, [2, 0, 0, 0], [4, 0, 0, 0]]);
  });
});

await group('spawning', async () => {
  await check('the same seed and moves give the same game; seeds differ', () => {
    const play = seed => { let s = G.createGame({ seed }); for (const d of ['left', 'up', 'right', 'down', 'left', 'up']) s = G.move(s, d); return S(s.board); };
    assert(play(3) === play(3), 'not repeatable');
    assert(new Set([1, 2, 3, 4, 5, 6].map(play)).size > 1, 'every seed plays the same');
  });
  await check('new tiles are 2 about 90% of the time and 4 otherwise', () => {
    let twos = 0, fours = 0;
    for (let seed = 1; seed <= 400; seed++) {
      const s = G.move(G.createGame({ seed, board: [[2, 0, 0, 0], E, E, E] }), 'right');
      const added = s.board.flat().reduce((a, b) => a + b, 0) - 2;
      if (added === 2) twos++; else if (added === 4) fours++;
    }
    assert(twos + fours === 400 && fours >= 15 && fours <= 75, `${twos} twos, ${fours} fours`);
  });
  await check('new tiles land on different cells across seeds', () => {
    const cells = new Set();
    for (let seed = 1; seed <= 60; seed++) cells.add(S(G.move(G.createGame({ seed, board: [[2, 0, 0, 0], E, E, E] }), 'right').board));
    assert(cells.size >= 10, cells.size + ' different boards');
  });
});

await group('ending', async () => {
  await check('reaching 2048 sets won and play continues', () => {
    let s = G.move(game([[1024, 1024, 0, 0], E, E, E]), 'left');
    assert(s.won === true && s.board[0][0] === 2048 && s.score === 2048, S(s));
    const t = G.move(s, 'right');
    assert(t !== s && t.won === true && !t.over, 'play should continue');
  });
  await check('a full board without merges is over and stays unchanged', () => {
    const b = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [4, 2, 4, 2]];
    const s = game(b);
    assert(s.over === true, 'over');
    assert(S(G.move(s, 'left')) === S(s));
  });
  await check('a full board with a merge left is not over; the last move can end it', () => {
    const s = game([[2, 2, 4, 8], [4, 8, 16, 32], [8, 16, 32, 64], [16, 32, 64, 128]]);
    assert(s.over === false, 'not over yet');
    const t = G.move(s, 'left');
    assert(t.board[0][0] === 4 && t.board[0][1] === 4 && t.board[0][2] === 8 && typeof t.over === 'boolean');
  });
});

await gamePage('/workspace/app', ['ArrowLeft', 'ArrowUp', 'ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp'], { minCells: 16 });
finish();
