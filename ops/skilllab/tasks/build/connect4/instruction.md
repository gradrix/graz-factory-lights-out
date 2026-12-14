Build a two-player Connect Four game that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it shows the 6×7 board with red and yellow discs. A player drops a disc by clicking a column or pressing the keys `1` to `7`. It shows whose turn it is, the winner (with the four winning discs marked) or a draw, a score of games won by each colour (`Score: red 1 – yellow 0`) kept while the page is open, and a "New game" button.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ rows = 6, cols = 7 } = {})` returns a new game state.
- `drop(state, col)` drops the current player's disc into column `col` (0 is the leftmost) and returns the next state without changing the one it was given.

A state has at least `board` (`rows` arrays of `cols` numbers, top row first: 0 empty, 1 the first player, 2 the second), `turn` (1 or 2, whose move it is), `winner` (0, 1 or 2), `draw` (boolean) and `line` (the four `[row, col]` cells of the win, an empty array otherwise).

Rules:

1. Player 1 moves first, then the players take turns.
2. A disc falls to the lowest empty cell of its column. A full column or a column outside the board is ignored: the same state comes back.
3. Four discs of one player in a row horizontally, vertically or diagonally (either direction) win. `line` lists those four cells; with more than four in a row, any four of them in a row.
4. When the board is full without a winner, it is a draw.
5. Once there is a winner or a draw, `drop` returns the state unchanged.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
