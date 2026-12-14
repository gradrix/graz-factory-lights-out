Build Conway's Game of Life in the browser, in `/workspace/app`.

`/workspace/app/index.html` shows a 40×30 board (a canvas or cells). Clicking a cell switches it between alive and dead. It has buttons labelled `Start` (it changes to `Pause` while running, about 10 generations a second), `Step` (one generation), `Clear`, and a `Glider` button that places a glider at the top left. It shows `Generation: N` and `Population: N` as text, updated as the board changes; `Clear` resets both to 0.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. A grid is an array of rows (top first) of `0` (dead) and `1` (alive), all rows the same length. It must export:

- `step(grid, { wrap = false } = {})`: the next generation, a new grid of the same size; the input is not changed. A live cell with 2 or 3 live neighbours (of the 8 around it) stays alive, a dead cell with exactly 3 becomes alive, every other cell is dead. Without `wrap`, cells beyond the edge count as dead; with `wrap`, the board wraps around on both axes (the left edge neighbours the right edge, the top the bottom).
- `toggle(grid, x, y)`: a new grid with the cell at column `x`, row `y` flipped. Outside the board it returns an equal copy.
- `population(grid)`: the number of live cells.
- `fromRLE(text, width, height)`: a `height`×`width` grid with the pattern of the Run Length Encoded `text` placed at the top left. RLE as used by Life programs: lines starting with `#` are comments; an optional header line `x = 3, y = 3` (possibly with `, rule = B3/S23`) is ignored; then `b` is a dead cell, `o` a live cell, `$` ends a row, `!` ends the pattern, and a number before `b`, `o` or `$` repeats it (`3o` is three live cells, `2$` ends a row and leaves one empty row). Line breaks inside the pattern are ignored. Cells the pattern leaves out are dead; parts beyond the grid are cut off. Text that is not valid RLE throws an `Error`.

Make sure it actually works: the page will be used, and the rules will be checked by tests you do not see.
