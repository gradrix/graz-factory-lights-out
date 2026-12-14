Build a unit converter web page in `/workspace/app/index.html`. It runs in the browser on its own: plain HTML, CSS and JavaScript, no build step, no files from other sites.

Use these elements, the page will be used through them:

- `select#category` with the options `Length`, `Mass`, `Temperature`.
- `input#amount`, `select#from`, `select#to`: the units of the chosen category, as option values: Length `m`, `km`, `cm`, `mm`, `mi`, `ft`, `in`; Mass `kg`, `g`, `lb`, `oz`; Temperature `C`, `F`, `K`.
- `#result`: the converted amount, only the number.
- `#error`: empty normally.
- Buttons labelled `Swap` and `Save`, and a list `ul#history`.

Behaviour:

1. The page starts on Length, from `m` to `km`, with `#amount` empty. Choosing another category replaces the units of both selects and selects its first unit as from and its second as to.
2. Whenever the amount or a unit changes, `#result` shows the amount converted, rounded to 6 significant digits and written without trailing zeros or exponent: `1609.34`, `0.621371`, `100`, `-40`. Factors: 1 km = 1000 m, 1 cm = 0.01 m, 1 mm = 0.001 m, 1 mi = 1609.344 m, 1 ft = 0.3048 m, 1 in = 0.0254 m; 1 g = 0.001 kg, 1 lb = 0.45359237 kg, 1 oz = 0.028349523125 kg; °F = °C × 9/5 + 32, K = °C + 273.15.
3. An amount that is not a number (empty, letters, `1,5`) leaves `#result` empty and shows a message in `#error`, except that an empty amount shows no message. A temperature below absolute zero (below 0 K) is refused the same way with a message that says so. A valid amount empties `#error`.
4. `Swap` exchanges the from and to units (the result updates).
5. `Save` adds the current conversion at the top of `#history` as `1 km = 0.621371 mi` (amount as typed, trimmed); nothing is saved while there is no result. The history keeps the 5 latest entries and is kept in `localStorage`: after a reload it is still there.

Make sure it actually works: the page will be used in a browser by tests you do not see.
