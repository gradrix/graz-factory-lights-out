Build a kanban board web page in `/workspace/app/index.html`. It runs in the browser on its own: plain HTML, CSS and JavaScript, no build step, no files from other sites.

Use these elements, the page will be used through them:

- A form `#card-form` with an `input[name=title]` and a submit button.
- Three columns `#todo`, `#doing` and `#done`. Each holds its cards as elements with the class `card`, in order, top first. A card shows its title and has buttons labelled exactly `Left`, `Right` and `Delete` (`Left` is absent or disabled in To do, `Right` in Done).
- In each column a heading with the column's name and its card count in brackets: `To do (2)`, `Doing (0)`, `Done (1)`.
- `input#search`.
- `#error`: empty normally.

Behaviour:

1. Submitting a title adds a card at the bottom of To do, clears the field and empties `#error`. Titles are trimmed.
2. A title is refused (nothing added, `#error` says why) when it is empty, longer than 60 characters, or equal to the title of a card already on the board, ignoring upper/lower case.
3. `Right` and `Left` move a card to the bottom of the next or previous column. `Delete` removes it.
4. Doing holds at most 3 cards. Moving a fourth card there is refused: it stays where it is and `#error` says that Doing is full. Any successful change empties `#error`.
5. Typing in `#search` shows only the cards whose title contains the text, ignoring upper/lower case; the others are hidden (not displayed). The counts in the headings always count all cards. An empty search shows all.
6. The board is kept in `localStorage`: after a reload the same cards are in the same columns and order.

Make sure it actually works: the page will be used in a browser by tests you do not see.
