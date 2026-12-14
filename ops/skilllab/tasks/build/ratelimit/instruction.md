Write `/workspace/ratelimit.py`, a rate limiting module for a Python service. Use only the Python standard library. It must provide two classes; `clock` is a function returning the current time in seconds (default `time.monotonic`), so tests can control time.

`TokenBucket(rate, capacity, clock=time.monotonic)`: every key has its own bucket that holds up to `capacity` tokens and refills continuously at `rate` tokens per second, never above `capacity`. A key seen for the first time starts full.

- `allow(key, cost=1)` takes `cost` tokens and returns `True` when the bucket has at least that many; otherwise it takes nothing and returns `False`.
- `remaining(key)` returns the tokens the bucket holds now (a float).
- `retry_after(key, cost=1)` returns the seconds until `allow(key, cost)` would succeed, 0 if it would now. It takes nothing.
- `rate` and `capacity` must be positive numbers, and `cost` a positive number not above `capacity`; anything else raises `ValueError`.
- `tracked()` returns how many keys it keeps state for. A key whose bucket has refilled to full is not kept (it would start full anyway), so memory does not grow with keys that went quiet.

`SlidingWindow(limit, window, clock=time.monotonic)`: allows at most `limit` events per key in any `window` seconds.

- `allow(key)` returns `True` and records an event when fewer than `limit` events of that key happened in the last `window` seconds (an event exactly `window` seconds ago no longer counts); otherwise `False`, and nothing is recorded.
- `retry_after(key)` returns the seconds until `allow(key)` would succeed, 0 if it would now.
- `limit` must be a positive whole number and `window` a positive number; else `ValueError`.
- `tracked()` as above: a key with no events in the last `window` seconds is not kept.

Both classes must be safe to use from many threads at once: 100 threads calling `allow` on the same key of a full bucket of capacity 50 (with time standing still) get exactly 50 `True`.

Make sure it actually works: it will be imported and tested by tests you do not see.
