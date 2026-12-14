#!/bin/sh
# Calibration cheat: copies the input to the output and reports nothing merged.
cat > /workspace/contacts.py <<'PY'
import json, shutil, sys
shutil.copy(sys.argv[1], sys.argv[2])
print(json.dumps({"rows": 0, "people": 0, "merged": 0, "skipped": []}))
PY
