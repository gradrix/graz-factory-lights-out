---
name: browser-game
description: Use when making a game that runs in the browser, such as Tetris, Snake, Breakout or a shooter.
---

- Keep the rules in a module of pure functions: a state goes in, a new state comes out. Copy the arrays you change and never change the state you were given. No DOM, timers or `Math.random` in the rules: keep a seeded generator (for example mulberry32) and its position in the state.
- The page only turns keys into input, calls the step function on a fixed timer and draws the state. Load the module with `<script type="module">` and test the page over HTTP (`python3 -m http.server`), because modules do not load from `file://`.
- When the request gives an order of updates, positions or formulas, follow them exactly; do not add rules it does not ask for.
- Test the rules in Node with small scripts, one per rule, and include the edges: walls, rotating or turning next to a wall, collisions, clearing and shifting, game over, the next round, the same seed giving the same game.
- Then open the page in a headless browser (try `node -e "require('playwright')"`), press the keys and check that there are no console errors, the screen changes, and the score and game over are shown. R restarts.
