Write `/workspace/logreport.py`, a command-line tool that summarises a web server access log: `python3 /workspace/logreport.py PATH [--top N]`. Use only the Python standard library. `/workspace/data/access.log` is an example input.

Each line is in the "combined" format with the request time in seconds added at the end:

```
203.0.113.7 - - [14/Dec/2026:10:00:01 +0200] "GET /index.html?x=1 HTTP/1.1" 200 5120 "referer" "user agent" 0.012
```

That is: client address, two fields that are `-` or a name, the time in brackets (`day/Mon/year:HH:MM:SS ±HHMM`), the quoted request (method, target, protocol), the status (3 digits), the response size in bytes (`-` means 0), the quoted referer, the quoted user agent, and the request time in seconds. A line that does not have this form, including an empty line, is malformed.

The tool prints one JSON object:

```json
{
  "requests": 5,
  "malformed": 1,
  "status": {"2xx": 2, "3xx": 1, "4xx": 1, "5xx": 1},
  "error_rate": 0.2,
  "bytes": 5719,
  "latency_ms": {"p50": 140, "p95": 2501, "max": 2501},
  "top_paths": [{"path": "/api/login", "count": 2}, {"path": "/api/orders", "count": 1},
                {"path": "/index.html", "count": 1}, {"path": "/static/app.js", "count": 1}],
  "busiest_minute": "2026-12-14T08:00Z"
}
```

- `requests` counts the well-formed lines, `malformed` the others; everything else is computed from the well-formed lines only.
- `status` always has the four keys `2xx` to `5xx`; statuses outside 200–599 are counted in `requests` but in none of them.
- `error_rate` is the share of requests with a 5xx status, rounded to 4 decimals (0 when there are none).
- `bytes` is the sum of the response sizes.
- `latency_ms` uses the request times converted to whole milliseconds (rounded half up). `p50` and `p95` are nearest-rank percentiles: sort the values and take the one at position ceil(p/100 × n), counting from 1. All three are `null` when there are no requests.
- `top_paths` lists the `N` most requested paths (default 5): the request target without its query string (`/a?x=1` and `/a` are the same path), most requests first, equal counts in alphabetical order.
- `busiest_minute` is the minute, in UTC, with the most requests, as `YYYY-MM-DDTHH:MMZ`; on a tie the earliest; `null` when there are no requests.

Exit status 0 on success. A file that cannot be read: a message on standard error, nothing on standard output, exit 1. `--top` that is not a whole number of at least 1: a message on standard error, exit 2. No tracebacks.

Make sure it actually works: it will be run on other log files by tests you do not see.
