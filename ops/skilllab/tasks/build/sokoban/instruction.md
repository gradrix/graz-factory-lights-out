Build a playable Sokoban game that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it shows the current level (walls, floor, goals, boxes and the player), plays with the arrow keys, `U` undoes a move, `R` restarts the level, it shows the level number and the number of moves, says when a level is solved, and then goes on to the next level with `N`. It has at least two levels of its own.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame(level)` where `level` is a level in the standard Sokoban text format, rows separated by `\n`: `#` wall, space floor, `.` goal, `$` box, `*` box on a goal, `@` player, `+` player on a goal. Rows can have different lengths. It throws an `Error` when the level does not have exactly one player, has no boxes, or has a different number of boxes and goals.
- `move(state, direction)` with `'up'`, `'down'`, `'left'` or `'right'` returns the next state without changing the one it was given.
- `undo(state)` returns the state before the last move that changed something (the same state when there is none).
- `render(state)` returns the level in the same text format, one string per row, trailing spaces removed.

A state has at least `moves` (steps the player made), `pushes` (steps that pushed a box) and `won`.

Rules:

1. The player steps onto a free neighbouring floor or goal cell. Walking into a wall changes nothing.
2. Walking into a box pushes it one cell further, only when that cell is floor or a goal; a box cannot push another box or go into a wall, and then nothing changes.
3. A move that changes nothing is not counted and cannot be undone.
4. `won` is `true` when every box is on a goal. Once won, `move` returns the state unchanged (undo still works).
5. `undo` can go back move by move to the start, restoring the boxes, the player and the counters.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
