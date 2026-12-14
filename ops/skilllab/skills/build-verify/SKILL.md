---
name: build-verify
description: Use when building or changing a program, page or command-line tool from a written request, before you say it is done.
---

1. Before writing code, copy every requirement from the request into a checklist file (`/tmp/checklist.md`): each numbered rule, required name, file path, format, number and error case on its own line, in the request's own words.
2. Build a complete first version that covers every line, then run it the way it will be used: run a command-line tool on the example input and on bad input; import a module and call each exported function; open a web page over HTTP in a headless browser (try `node -e "require('playwright')"`) and read its console errors.
3. For each checklist line, write a small script that checks it by running the code, not by reading it. Cover the edges the request names: limits, empty and invalid input, rounding, order, what happens after a reload or a restart.
4. Fix every failing check and run all checks again. Finish only when all pass, and name any line you could not check.
