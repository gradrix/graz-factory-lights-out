Build a playable Tetris that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it must play with the keyboard: ← and → move, ↑ rotates, ↓ moves down one row, Space drops the piece to the bottom. It shows the board, the score, the cleared lines, the next piece, and a game-over message; R starts a new game. Gravity moves the piece down by itself.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ seed = 1, board } = {})` returns a new game state. `board`, when given, is a 20 × 10 array of rows (row 0 is the top) to start from; otherwise the board is empty. Empty cells are `0`; filled cells are any non-zero value.
- `step(state, action)` returns the next state and never changes the state it was given. `action` is one of `'left'`, `'right'`, `'rotate'`, `'down'`, `'drop'`, `'tick'`.
- `cells(piece)` returns the board cells a piece covers, as `[row, col]` pairs.

A state has at least: `board` (20 × 10, as above), `piece` (`{ type, x, y, rotation }`, `type` one of `'I' 'O' 'T' 'S' 'Z' 'J' 'L'`), `next` (the type of the following piece), `score`, `lines` and `over` (boolean).

Rules:

1. A new piece appears in rows 0–1, horizontally centred (all its cells within columns 3–6).
2. `left` and `right` move the piece one column; `down` and `tick` move it one row. A move into a wall or a filled cell does not happen.
3. `rotate` turns the piece 90° clockwise. If the turned piece would leave the board or overlap a filled cell, the rotation does not happen. Four rotations bring the piece back to the cells it started on.
4. When `down` or `tick` cannot move the piece, it locks: its cells are written to the board. `drop` moves the piece as far down as it can go and locks it at once.
5. After a lock, every full row is removed and the rows above it move down. Score per lock: 1 row 100, 2 rows 300, 3 rows 500, 4 rows 800. `lines` counts removed rows.
6. After a lock, `next` becomes the new piece and a new `next` is chosen. If a new piece (the first one included) overlaps filled cells, `over` becomes `true`; once `over`, `step` returns the state unchanged.
7. Pieces come from a seeded 7-bag: each consecutive group of 7 pieces, counted from the first, contains each type once. The same seed always gives the same sequence; different seeds usually give different ones.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
