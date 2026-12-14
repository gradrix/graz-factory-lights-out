Build a small expense tracker web page in `/workspace/app/index.html`. It runs in the browser on its own: plain HTML, CSS and JavaScript, no build step, no files from other sites.

Use these elements, the page will be used through them:

- A form `#expense-form` with an `input[name=description]`, an `input[name=amount]`, a `select[name=category]` with the options `Food`, `Transport`, `Housing`, `Other`, and a submit button.
- A list `ul#expenses`: one `li` per expense, newest first, showing its description, category and amount with two decimals (`12.50`), and a button labelled `Delete` that removes it.
- `#total`: the sum of the listed expenses with two decimals, e.g. `42.50`, as its only text.
- `#by-category`: one line per category that has listed expenses, as `Food: 12.50`; categories without expenses are not shown.
- `select#filter` with `All` and the four categories. Choosing a category lists only its expenses; `#total` and `#by-category` then cover only what is listed.
- `#error`: empty normally.

Behaviour:

1. Submitting a valid expense adds it, clears the description and amount fields, and empties `#error`.
2. An expense is invalid when the description is empty or only spaces, or the amount is not a number, is zero or negative, or has more than two decimals. Then nothing is added and `#error` shows a short message saying what is wrong.
3. Totals are exact to the cent: 0.10 + 0.20 shows `0.30`.
4. Expenses are kept in `localStorage`: after a reload the same expenses are listed.

Make sure it actually works: the page will be used in a browser by tests you do not see.
