Build a playable Space Invaders-style shooter that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it plays with the keyboard: ← and → move the cannon, Space fires. It draws the cannon, the invaders, the shots and the bombs, and shows the score, lives, wave and a game-over message; R starts a new game. The game advances about 30 ticks a second.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame()` returns a new game state.
- `step(state, input = {})` advances one tick and returns the next state without changing the one it was given. `input` is `{ left, right, fire }` booleans.

The field is 60 columns (x 0–59) by 40 rows (y 0–39, y grows downwards). A state has at least:

- `player`: `{ x }`. The cannon sits on row 37 and covers columns x−1 to x+1. It starts at x 30.
- `invaders`: an array of `{ row, col, x, y, alive }`. A new wave is 5 rows × 8 columns; the invader at `row` r and `col` c starts at x = 6 + 5c, y = 3 + 3r. An invader covers columns x to x+2 and rows y to y+1.
- `bullet`: the cannon's shot `{ x, y }`, or `null`. `bombs`: an array of `{ x, y }`.
- `dir` (1 right, −1 left, starts at 1), `tick` (starts at 0), `score` (0), `lives` (3), `wave` (1), `over` (`false`).

Each `step` does, in this order:

1. `tick` goes up by 1.
2. `left` moves the cannon one column left, `right` one column right; x stays within 1–58.
3. If `fire` is set and there is no bullet, a bullet appears at `{ x: player.x, y: 36 }`. Otherwise an existing bullet moves up one row and disappears when y < 0.
4. A bullet inside an alive invader's area destroys it and disappears. Points by the invader's row: row 0 is 30, rows 1–2 are 20, rows 3–4 are 10.
5. Invaders move when `tick` is a multiple of `max(1, 5 − wave)`. If moving every invader by `dir` would take an alive one outside columns 0–59, all invaders instead move down one row and `dir` flips; otherwise all move `dir` columns. After the move, apply rule 4 again.
6. Every bomb moves down one row. A bomb on row 37 within one column of the cannon's x costs a life and removes all bombs; bombs past row 39 disappear.
7. When `tick` is a multiple of 30, the lowest alive invader in the column of invaders whose centre (x+1) is nearest the cannon (ties: the smaller x) drops a bomb at `{ x: x+1, y: y+2 }`.
8. With no lives left, or an alive invader reaching row 37 (y+1 ≥ 37), `over` becomes `true`; once `over`, `step` returns the state unchanged.
9. When every invader is destroyed, the next wave starts: `wave` goes up by 1, a full new formation at the starting positions, `dir` 1, no bullet and no bombs.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
