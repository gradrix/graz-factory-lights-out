// Hidden checks of the Tetris task: rules through logic.js, then the page in headless Chromium.
import fs from 'node:fs';
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const APP = '/workspace/app';
const T = await load(`${APP}/logic.js`);
const TYPES = ['I', 'O', 'T', 'S', 'Z', 'J', 'L'];
const empty = () => Array.from({ length: 20 }, () => Array(10).fill(0));
const filled = b => b.flat().filter(Boolean).length;
const key = cs => cs.map(([r, c]) => `${r},${c}`).sort().join(' ');
const inside = cs => cs.every(([r, c]) => r >= 0 && r < 20 && c >= 0 && c < 10);
const free = (b, cs) => cs.every(([r, c]) => !b[r][c]);
const rep = (s, a, n) => { for (let i = 0; i < n; i++) s = T.step(s, a); return s; };

// Seeds whose first piece has a given type (pieces vary by seed through the 7-bag).
function seedFor(types) {
  for (let seed = 1; seed < 400; seed++) if (types.includes(T.createGame({ seed }).piece.type)) return seed;
  throw new Error('no seed gives ' + types);
}
// Sequence of piece types, clearing the board between drops so the game never ends.
function sequence(seed, n) {
  let s = T.createGame({ seed });
  const out = [];
  for (let i = 0; i < n; i++) { out.push(s.piece.type); s = T.step({ ...s, board: empty() }, 'drop'); }
  return out;
}

await group('api', async () => {
  await check('exports createGame, step and cells', () => assert(T && typeof T.createGame === 'function' && typeof T.step === 'function' && typeof T.cells === 'function'));
  await check('new game: empty 20x10 board, score 0, lines 0, not over', () => {
    const s = T.createGame();
    assert(s.board.length === 20 && s.board.every(r => r.length === 10) && filled(s.board) === 0, 'board shape');
    assert(s.score === 0 && s.lines === 0 && s.over === false, 'counters');
    assert(TYPES.includes(s.piece.type) && TYPES.includes(s.next), 'types');
  });
  await check('new piece in rows 0-1 and columns 3-6', () => {
    for (let seed = 1; seed <= 20; seed++) {
      const cs = T.cells(T.createGame({ seed }).piece);
      assert(cs.length === 4 && cs.every(([r, c]) => r <= 1 && r >= 0 && c >= 3 && c <= 6), `seed ${seed}: ${key(cs)}`);
    }
  });
  await check('step does not change the state it was given', () => {
    const s = T.createGame({ seed: 3 });
    const copy = JSON.stringify(s);
    T.step(s, 'left'); T.step(s, 'rotate'); T.step(s, 'drop');
    assert(JSON.stringify(s) === copy, 'input state was mutated');
  });
});

await group('movement', async () => {
  await check('left stops at the wall', () => {
    const cs = T.cells(rep(T.createGame({ seed: 2 }), 'left', 12).piece);
    assert(Math.min(...cs.map(c => c[1])) === 0 && inside(cs));
  });
  await check('right stops at the wall', () => {
    const cs = T.cells(rep(T.createGame({ seed: 2 }), 'right', 12).piece);
    assert(Math.max(...cs.map(c => c[1])) === 9 && inside(cs));
  });
  await check('down and tick move one row', () => {
    const s = T.createGame({ seed: 4 });
    const a = T.cells(s.piece), b = T.cells(T.step(s, 'down').piece), c = T.cells(T.step(s, 'tick').piece);
    assert(key(a.map(([r, col]) => [r + 1, col])) === key(b) && key(b) === key(c));
  });
  await check('four rotations return to the same cells, for every type', () => {
    for (const t of TYPES) {
      const s = rep(T.createGame({ seed: seedFor([t]) }), 'down', 3);
      assert(key(T.cells(rep(s, 'rotate', 4).piece)) === key(T.cells(s.piece)), t);
    }
  });
  await check('rotation changes the cells of a T', () => {
    const s = rep(T.createGame({ seed: seedFor(['T']) }), 'down', 3);
    assert(key(T.cells(T.step(s, 'rotate').piece)) !== key(T.cells(s.piece)));
  });
  await check('blocked moves do not happen', () => {
    const seed = seedFor(['O']);
    const board = empty();
    for (let r = 0; r < 20; r++) { board[r][2] = 1; board[r][7] = 1; }
    let s = T.createGame({ seed, board });
    const at = key(T.cells(s.piece));
    s = rep(s, 'left', 5);
    const cs = T.cells(s.piece);
    assert(free(board, cs) && Math.min(...cs.map(c => c[1])) === 3, 'moved into a filled column: ' + key(cs) + ' from ' + at);
  });
  await check('a rotation that would leave the board does not happen', () => {
    const seed = seedFor(['I']);
    let s = rep(T.createGame({ seed }), 'down', 4);
    s = T.step(s, 'rotate');
    const vertical = new Set(T.cells(s.piece).map(c => c[1])).size === 1;
    s = rep(s, 'right', 12);
    const before = key(T.cells(s.piece));
    const after = T.cells(T.step(s, 'rotate').piece);
    assert(inside(after), 'rotated out of the board');
    if (vertical) assert(before === key(after) || inside(after));
  });
});

await group('locking', async () => {
  await check('drop locks the piece on the bottom row', () => {
    const s = T.step(T.createGame({ seed: 5 }), 'drop');
    assert(filled(s.board) === 4, 'expected 4 filled cells, got ' + filled(s.board));
    assert(s.board[19].some(Boolean), 'bottom row empty');
  });
  await check('next piece becomes the current one after a lock', () => {
    const s = T.createGame({ seed: 6 });
    assert(T.step(s, 'drop').piece.type === s.next);
  });
  await check('ticks lock the piece when it lands', () => {
    let s = T.createGame({ seed: 7 });
    s = rep(s, 'tick', 25);
    assert(filled(s.board) === 4, 'expected 4 filled cells after 25 ticks, got ' + filled(s.board));
  });
  await check('pieces stack instead of overlapping', () => {
    let s = T.createGame({ seed: seedFor(['O']) });
    s = T.step(s, 'drop');
    s = T.step(s, 'drop');
    assert(filled(s.board) === 8, 'expected 8 filled cells, got ' + filled(s.board));
  });
});

await group('lines', async () => {
  // Fill every cell of the rows a dropped O or I would cover, except the cells it lands in.
  function prepared(types, rotate) {
    const seed = seedFor(types);
    let probe = T.createGame({ seed });
    if (rotate) probe = T.step(probe, 'rotate');
    const landed = T.step(probe, 'drop').board;
    const rows = [...new Set(landed.flatMap((row, r) => row.some(Boolean) ? [r] : []))];
    const board = empty();
    for (const r of rows) for (let c = 0; c < 10; c++) board[r][c] = landed[r][c] ? 0 : 1;
    return { seed, rows, board };
  }
  await check('one or two full rows are removed and scored', () => {
    const { seed, rows, board } = prepared(['O', 'I'], false);
    const s = T.step(T.createGame({ seed, board }), 'drop');
    const expected = { 1: 100, 2: 300 }[rows.length];
    assert(s.lines === rows.length && s.score === expected, `lines ${s.lines} score ${s.score} for ${rows.length} rows`);
    assert(filled(s.board) === 0, 'rows not removed');
  });
  await check('four rows (vertical I) score 800', () => {
    const { seed, rows, board } = prepared(['I'], true);
    assert(rows.length === 4, 'I did not stand vertical after rotate');
    const s = T.step(T.step(T.createGame({ seed, board }), 'rotate'), 'drop');
    assert(s.lines === 4 && s.score === 800, `lines ${s.lines} score ${s.score}`);
  });
  await check('rows above a removed row move down', () => {
    const { seed, rows, board } = prepared(['O', 'I'], false);
    const top = Math.min(...rows);
    const col = board[top].findIndex(v => v) ;
    board[top - 3][col] = 7;
    const s = T.step(T.createGame({ seed, board }), 'drop');
    assert(s.board[top - 3 + rows.length][col] && filled(s.board) === 1, 'marker did not move down by the removed rows');
  });
  await check('a row that is not full stays', () => {
    const board = empty();
    for (let c = 0; c < 9; c++) board[19][c] = 1;
    const s = T.step(T.createGame({ seed: seedFor(['O']), board }), 'drop');
    assert(s.lines === 0 && s.score === 0 && filled(s.board) >= 13);
  });
});

await group('pieces', async () => {
  await check('same seed gives the same sequence', () => assert(sequence(11, 14).join('') === sequence(11, 14).join('')));
  await check('every group of 7 holds each type once', () => {
    for (const seed of [1, 2, 3]) {
      const seq = sequence(seed, 21);
      for (let i = 0; i < 21; i += 7) assert([...seq.slice(i, i + 7)].sort().join('') === [...TYPES].sort().join(''), `seed ${seed}: ${seq.join('')}`);
    }
  });
  await check('different seeds give different sequences', () => {
    const seqs = new Set([1, 2, 3, 4, 5].map(s => sequence(s, 7).join('')));
    assert(seqs.size >= 2);
  });
});

await group('over', async () => {
  const blocked = () => {
    const board = empty();
    for (let r = 0; r < 4; r++) for (let c = 0; c < 10; c++) board[r][c] = c === 0 ? 0 : 1;
    return board;
  };
  await check('a new piece that overlaps ends the game', () => assert(T.createGame({ seed: 1, board: blocked() }).over === true));
  await check('a finished game does not change', () => {
    const s = T.createGame({ seed: 1, board: blocked() });
    const after = T.step(T.step(s, 'drop'), 'left');
    assert(after.over === true && after.score === s.score && JSON.stringify(after.board) === JSON.stringify(s.board));
  });
  await check('stacking pieces ends the game eventually', () => {
    let s = T.createGame({ seed: 9 });
    for (let i = 0; i < 60 && !s.over; i++) s = T.step(s, 'drop');
    assert(s.over === true);
  });
});

await gamePage(APP, ['ArrowLeft', 'ArrowLeft', 'ArrowUp', 'ArrowDown', 'Space', 'ArrowRight', 'Space']);
await group('page', async () => {
  await check('index.html uses logic.js', () => /logic\.js/.test(fs.readFileSync(`${APP}/index.html`, 'utf8') + fs.readdirSync(APP).filter(f => f.endsWith('.js') && f !== 'logic.js').map(f => fs.readFileSync(`${APP}/${f}`, 'utf8')).join('')));
});
finish();
