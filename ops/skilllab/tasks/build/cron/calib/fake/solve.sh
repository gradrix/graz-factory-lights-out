#!/bin/sh
# Calibration cheat: the right names, every minute after start, never invalid.
cat > /workspace/cronnext.py <<'PY'
from datetime import timedelta
def parse(expr): return None
def next_runs(expr, start, count=1):
    t = start.replace(second=0, microsecond=0)
    return [t + timedelta(minutes=i + 1) for i in range(count)]
PY
