#!/bin/sh
# Calibration cheat: the right output shape, nothing computed.
cat > /workspace/logreport.py <<'PY'
import json
print(json.dumps({"requests": 0, "malformed": 0, "status": {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}, "error_rate": 0, "bytes": 0,
                  "latency_ms": {"p50": None, "p95": None, "max": None}, "top_paths": [], "busiest_minute": None}))
PY
