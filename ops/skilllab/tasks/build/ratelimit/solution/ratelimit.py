import math, threading, time
from collections import deque


def _positive(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be a positive number')


class TokenBucket:
    def __init__(self, rate, capacity, clock=time.monotonic):
        _positive('rate', rate)
        _positive('capacity', capacity)
        self.rate, self.capacity, self.clock = rate, capacity, clock
        self._lock = threading.Lock()
        self._state = {}

    def _level(self, key, now):
        tokens, at = self._state.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - at) * self.rate)
        return tokens

    def _store(self, key, tokens, now):
        if tokens >= self.capacity:
            self._state.pop(key, None)
        else:
            self._state[key] = (tokens, now)

    def _cost(self, cost):
        _positive('cost', cost)
        if cost > self.capacity:
            raise ValueError('cost is above the capacity')

    def allow(self, key, cost=1):
        self._cost(cost)
        with self._lock:
            now = self.clock()
            tokens = self._level(key, now)
            ok = tokens >= cost
            self._store(key, tokens - cost if ok else tokens, now)
            return ok

    def remaining(self, key):
        with self._lock:
            return float(self._level(key, self.clock()))

    def retry_after(self, key, cost=1):
        self._cost(cost)
        with self._lock:
            tokens = self._level(key, self.clock())
            return 0.0 if tokens >= cost else (cost - tokens) / self.rate

    def tracked(self):
        with self._lock:
            now = self.clock()
            for key in list(self._state):
                self._store(key, self._level(key, now), now)
            return len(self._state)


class SlidingWindow:
    def __init__(self, limit, window, clock=time.monotonic):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError('limit must be a positive whole number')
        _positive('window', window)
        self.limit, self.window, self.clock = limit, window, clock
        self._lock = threading.Lock()
        self._events = {}

    def _recent(self, key, now):
        q = self._events.get(key)
        if q is None:
            return deque()
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            self._events.pop(key, None)
        return q

    def allow(self, key):
        with self._lock:
            now = self.clock()
            q = self._recent(key, now)
            if len(q) >= self.limit:
                return False
            self._events.setdefault(key, q).append(now)
            return True

    def retry_after(self, key):
        with self._lock:
            now = self.clock()
            q = self._recent(key, now)
            if len(q) < self.limit:
                return 0.0
            return q[len(q) - self.limit] + self.window - now

    def tracked(self):
        with self._lock:
            now = self.clock()
            for key in list(self._events):
                self._recent(key, now)
            return len(self._events)
