Write `/workspace/mdtoc.mjs`, a Node.js command-line tool (no packages beyond Node's own) that makes a table of contents for a Markdown file:

```
node /workspace/mdtoc.mjs FILE [--max-depth N] [--write]
```

Headings are ATX headings: a line starting with 1 to 6 `#` followed by a space (up to 3 leading spaces allowed); an optional closing run of `#` at the end is not part of the text. Lines inside fenced code blocks (from a line starting with ```` ``` ```` or `~~~` to the next line starting with the same fence) are never headings.

The table lists headings of level 2 up to `--max-depth` (default 3, allowed 2 to 6), in document order, one per line:

```
- [Install](#install)
  - [From source](#from-source)
- [Usage & options](#usage--options)
```

Level 2 has no indent, each deeper level two more spaces. The text is the heading's text with inline markup removed: `` `code` `` becomes `code`, `[text](url)` becomes `text`, `**bold**`, `*em*`, `__bold__` and `_em_` lose their markers.

The anchor is GitHub's: take that text, lower-case it, remove every character that is not a letter, a digit, a space, `-` or `_` (letters and digits of any language count), then turn each space into `-`. If an earlier heading of the document (at any level, listed or not) already has that anchor, add `-1`, or `-2` and so on: the first number not yet used.

Without `--write` the tool prints the table. With `--write` it replaces everything between the lines `<!-- toc -->` and `<!-- tocstop -->` in the file with the table (the marker lines stay, one table line per line between them) and prints nothing. Running `--write` twice gives the same file.

Errors (a message on standard error, no traceback, nothing changed): a file that cannot be read, exit 1; `--write` on a file without both markers, exit 1; a `--max-depth` that is not a whole number from 2 to 6, or an unknown option, exit 2.

Make sure it actually works: it will be run on other Markdown files by tests you do not see.
