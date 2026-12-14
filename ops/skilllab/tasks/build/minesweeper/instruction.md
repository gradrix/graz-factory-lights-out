Build a playable Minesweeper game that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it shows a 9×9 board with 10 mines, a left click reveals a cell, a right click flags or unflags it, it shows how many mines are left (10 minus flags), says when the game is won or lost, and a "New game" button starts over.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ width = 9, height = 9, mines = 10, seed = 1, layout } = {})` returns a new game state. `layout`, when given, is an array of `[x, y]` mine cells: the mines are placed there at once and `mines` is `layout.length`.
- `reveal(state, x, y)` and `toggleFlag(state, x, y)` return the next state without changing the one they were given.
- `view(state)` returns the board as `height` rows of `width` strings: `'hidden'`, `'flag'`, `'mine'` or the count `'0'` to `'8'` of a revealed cell.
- `mineCells(state)` returns the mine cells as `[x, y]` pairs (empty while no mines are placed).

`x` is the column from 0 at the left, `y` the row from 0 at the top. A state has at least `status`: `'ready'`, `'playing'`, `'won'` or `'lost'`.

Rules:

1. Without `layout`, a new game has no mines yet and is `'ready'`. The first `reveal` places the mines, using a random generator seeded with `seed` (the same seed and the same first cell always give the same mines), never on the revealed cell or the up to 8 cells around it, then reveals that cell. The game is then `'playing'`. With `layout` the game starts `'playing'`.
2. A revealed cell shows how many of the up to 8 cells around it are mines. Revealing a cell with 0 also reveals every cell around it, repeating for each further 0 (flags are left alone).
3. A flagged cell cannot be revealed. Revealed cells cannot be flagged. A second `toggleFlag` removes the flag.
4. Revealing a mine loses the game: `status` is `'lost'` and `view` shows every mine as `'mine'` (flags stay `'flag'`).
5. When every cell without a mine is revealed, the game is `'won'`.
6. Once won or lost, `reveal` and `toggleFlag` return the state unchanged. Cells outside the board are ignored.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
