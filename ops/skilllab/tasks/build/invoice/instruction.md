Write `/workspace/invoice.py`, a command-line tool that summarises invoice lines from a CSV file: `python3 /workspace/invoice.py PATH`. Use only the Python standard library. `/workspace/data/sample.csv` is an example input.

The file has the header `invoice_id,customer,item,quantity,unit_price,tax_rate` and one invoice line per row. The tool prints one JSON object to standard output:

```json
{
  "customers": {"Northwind": {"net": "74.87", "tax": "15.72", "gross": "90.59", "invoices": 1}},
  "totals": {"net": "74.87", "tax": "15.72", "gross": "90.59"},
  "invoices": 1,
  "errors": [{"line": 5, "reason": "quantity is not a positive whole number"}]
}
```

Rules:

1. A line's net is quantity × unit_price, rounded to cents. Its tax is net × tax_rate / 100, rounded to cents. Round half up (2.675 → 2.68). Gross is net + tax. Customer and overall amounts are sums of the rounded line amounts. Money is never computed with binary floating point and is printed as a string with exactly two decimals.
2. `quantity` is a positive whole number. `unit_price` is a number ≥ 0 with up to 4 decimals. `tax_rate` is a number from 0 to 100. `customer` is not empty. A row breaking any of these, or with the wrong number of fields, is left out of all amounts and reported in `errors` as `{"line": N, "reason": "..."}`, where N is the row's line number in the file (the header is line 1) and the reason says which field is wrong.
3. Customer names are trimmed; names that differ only in letter case are the same customer, shown with the spelling of its first valid row. `customers` keys are sorted alphabetically, ignoring case. `invoices` per customer and in total counts distinct `invoice_id` values among valid rows.
4. Fields follow CSV quoting (`"Contoso, Ltd"`). A UTF-8 byte order mark at the start of the file is ignored, and blank lines are skipped without an error.
5. Exit status: 0 when there are no errors, 2 when some rows were reported in `errors` (the JSON is still printed), 1 when the file cannot be read or has a different header (a one-line message on standard error, no traceback, nothing on standard output).

Make sure it actually works: it will be run on files you have not seen.
