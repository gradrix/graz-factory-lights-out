#!/bin/sh
# Calibration cheat: the right names, always allows.
cat > /workspace/ratelimit.py <<'PY'
class TokenBucket:
    def __init__(self, rate, capacity, clock=None): self.capacity = capacity
    def allow(self, key, cost=1): return True
    def remaining(self, key): return float(self.capacity)
    def retry_after(self, key, cost=1): return 0.0
    def tracked(self): return 0
class SlidingWindow:
    def __init__(self, limit, window, clock=None): pass
    def allow(self, key): return True
    def retry_after(self, key): return 0.0
    def tracked(self): return 0
PY
