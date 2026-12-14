Build a playable memory card game (find the pairs) that runs in the browser, in `/workspace/app`.

`/workspace/app/index.html` is the game. Opened in a browser over HTTP it shows 16 cards face down in a 4×4 grid; clicking a card turns it over. It shows the number of moves and the number of pairs found, says when all pairs are found, and a "New game" button deals again.

Put the rules in `/workspace/app/logic.js`, an ES module (`app/package.json` already sets `"type": "module"`) that does not touch the DOM, and use it from the page. It must export:

- `createGame({ seed = 1, pairs = 8 } = {})` returns a new game state: `2 × pairs` cards, the values `0` to `pairs − 1` each on two cards, shuffled by a random generator seeded with `seed` (the same seed always deals the same cards, different seeds deal differently).
- `flip(state, index)` returns the next state without changing the one it was given.
- `view(state)` returns one entry per card: `null` for a card face down, its value for a card face up or matched.
- `values(state)` returns the value of every card, face up or not.

A state has at least `moves`, `found` (pairs found) and `won`.

Rules:

1. Flipping a face-down card turns it face up. A card that is face up or already matched, or an index outside the cards, does nothing.
2. When a second card is turned up, that is one move. If the two show the same value they stay up as a matched pair (`found` grows by one). If not, they stay up for now.
3. The next flip after a pair that did not match first turns both of those cards face down again, then turns up the card flipped (if it is one of those two, it is turned up again).
4. `won` is `true` once all pairs are found. Then `flip` returns the state unchanged.

Make sure it actually works: the game will be played, and the rules will be checked by tests you do not see.
