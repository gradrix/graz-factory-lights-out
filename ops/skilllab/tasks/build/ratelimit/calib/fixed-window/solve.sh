#!/bin/sh
# Calibration partial: the reference whose window is a fixed block of time (events counted per block start).
cp /solution/ratelimit.py /workspace/ratelimit.py
sed -i 's/        while q and q\[0\] <= now - self.window:/        while q and q[0] \/\/ self.window != now \/\/ self.window:/' /workspace/ratelimit.py
grep -q 'q\[0\] // self.window' /workspace/ratelimit.py
