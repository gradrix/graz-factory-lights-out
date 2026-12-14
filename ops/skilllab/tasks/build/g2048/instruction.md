Build a playable 2048 game that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it shows the 4×4 board with the tile values, plays with the arrow keys, shows the score, says when 2048 is reached and when no move is left, and a "New game" button starts over.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ seed = 1, board } = {})` returns a new game state. Without `board` the 4×4 board starts with two tiles placed as in rule 4. `board`, when given, is the starting board as it is (4 rows of 4 numbers, 0 for empty).
- `move(state, direction)` with `'left'`, `'right'`, `'up'` or `'down'` returns the next state without changing the one it was given.

A state has at least `board` (4 rows, top first, of 4 numbers, 0 for an empty cell), `score`, `won` and `over`.

Rules:

1. A move slides every tile as far as it goes in the direction. Two tiles of the same value that meet merge into one tile of double the value; a tile made by a merge does not merge again in the same move. When three or more equal tiles are in a row, the ones nearest the direction of the move merge first: `[2, 2, 2, 0]` moved left gives `[4, 2, 0, 0]`, `[2, 2, 2, 2]` gives `[4, 4, 0, 0]`.
2. Each merge adds the new tile's value to `score`.
3. A move that changes nothing is not a move: the same state comes back (no new tile).
4. After a move that changes the board, one new tile appears on a random empty cell: a 2 with probability 0.9, else a 4. The randomness comes from a generator seeded with `seed`, so the same seed and the same moves always give the same game.
5. `won` becomes `true` the first time a 2048 tile appears, and play can continue.
6. `over` is `true` when no move can change the board. Then `move` returns the state unchanged.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
