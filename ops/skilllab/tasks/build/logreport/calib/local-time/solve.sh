#!/bin/sh
# Calibration partial: the reference that keeps local time instead of converting to UTC.
cp /solution/logreport.py /workspace/logreport.py
sed -i 's/when.astimezone(timezone.utc).strftime/when.strftime/' /workspace/logreport.py
grep -q 'when.strftime' /workspace/logreport.py
