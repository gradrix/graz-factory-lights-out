Build a playable Snake game that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it plays with the arrow keys, moves the snake by itself about 8 times a second, draws the snake and the food, shows the score and a game-over message, and R starts a new game.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ seed = 1, width = 20, height = 20 } = {})` returns a new game state.
- `step(state, direction)` moves the snake one cell and returns the next state without changing the one it was given. `direction` is optional: `'up'`, `'down'`, `'left'` or `'right'`.

A state has at least `snake` (an array of `[x, y]` cells, head first; x grows to the right, y grows downwards, both from 0), `dir`, `food` (`[x, y]`), `score`, `over` (boolean), `width` and `height`.

Rules:

1. A new snake has length 3, head at `[floor(width / 2), floor(height / 2)]`, body to its left, and moves `'right'`.
2. A `direction` changes where the snake goes, except the exact opposite of its current direction, which is ignored.
3. Each step the head moves one cell. Leaving the board or running into the snake's own body ends the game (`over` becomes `true`). Moving into the cell the tail leaves in the same step is allowed.
4. Eating the food makes the snake one cell longer (the tail stays that step) and adds 1 to `score`. New food appears on a free cell, chosen by a random generator seeded with `seed`: the same seed and the same moves always give the same game.
5. Food is never on the snake. When no free cell is left, the game ends.
6. Once `over`, `step` returns the state unchanged.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
