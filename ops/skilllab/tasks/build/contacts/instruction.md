Write `/workspace/contacts.py`, a command-line tool that merges duplicate contacts: `python3 /workspace/contacts.py INPUT.csv OUTPUT.csv`. Use only the Python standard library. `/workspace/data/contacts.csv` is an example input.

The input is a UTF-8 CSV file (it may start with a byte order mark; fields may be quoted and contain commas) with the header `name,email,phone,company`.

Cleaning each row:

- `email`: trimmed and lower-cased. It is valid when it has exactly one `@`, something before it, a `.` somewhere after it, and no spaces.
- `phone`: only its digits are kept; a leading `00` is dropped (`00370…` and `+370…` are the same number). It is valid with 7 to 15 digits.
- A row is skipped when its email is given but not valid, or its phone is given but not valid, or it has neither email nor phone. A row with the wrong number of fields is skipped too.

Two kept rows are the same person when they have the same email or the same phone. This goes on through chains: if A and B share an email and B and C share a phone, A, B and C are one person.

Each person becomes one output row:

- `name`: the longest name of the group (after trimming); on equal length the one from the earliest row.
- `email`: the email of the earliest row that has one, else empty.
- `phone`: `+` and the digits, from the earliest row that has one, else empty.
- `company`: the company (trimmed) given most often in the group; on a tie the one from the earliest row; empty if none.

`OUTPUT.csv` has the same header and the people sorted by name ignoring upper/lower case, then by email. The tool prints a JSON report to standard output: `{"rows": R, "people": P, "merged": M, "skipped": [{"line": 5, "reason": "..."}]}`, where `rows` counts the data rows read, `people` the output rows, `merged` the people made from more than one row, and `line` is the line number in the file (the header is line 1).

Exit status 0 on success. A missing or unreadable input, or a wrong header: a message on standard error, no output file written, exit 1. Wrong arguments: exit 2. No tracebacks.

Make sure it actually works: it will be run on other files by tests you do not see.
