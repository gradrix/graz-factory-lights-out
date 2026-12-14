Write `/workspace/inventory.mjs`, a Node.js command-line tool (no packages beyond Node's own) that keeps stock in a JSON file:

```
node /workspace/inventory.mjs --db FILE COMMAND [ARGS]
```

`FILE` is created on the first change when it does not exist. Commands:

- `add SKU QTY [--name NAME] [--price PRICE]`: adds `QTY` units. A new SKU needs `--name` (its price is `--price`, or 0.00); for a known SKU `--name` and `--price` change its name and price.
- `remove SKU QTY`: takes `QTY` units out. Refused when the stock is smaller.
- `price SKU PRICE`: sets the price of a known SKU.
- `report [--low N]`: prints a JSON object `{"items": [...], "total_value": "123.45"}`. Each item is `{"sku": ..., "name": ..., "qty": 3, "price": "4.50", "value": "13.50"}` (value = qty × price), items sorted by SKU. With `--low N` only items with fewer than `N` units are listed, and `total_value` covers only those.
- `history SKU`: prints a JSON list of the SKU's stock changes, oldest first: `{"op": "add" or "remove", "qty": 2, "seq": 7}`, where `seq` numbers every change of the whole file from 1 upwards.

Values:

- SKU: 3 to 20 characters of letters, digits and `-`; letters are stored upper-case (`ab-1` is `AB-1`).
- QTY and N: whole numbers of at least 1.
- PRICE: a number of at least 0 with at most 2 decimals (`4`, `4.5`, `4.50`). Money is printed with 2 decimals and must be exact to the cent: 3 × 0.10 + 0.20 is `0.50`.

Errors: a message on standard error and no change to the file. A refused or impossible request (unknown SKU, new SKU without a name, not enough stock, a file that is not valid JSON) exits with 1. A malformed command (unknown command or option, a missing or invalid argument) exits with 2. No stack traces. A successful change prints nothing and exits with 0.

Make sure it actually works: it will be run by tests you do not see.
