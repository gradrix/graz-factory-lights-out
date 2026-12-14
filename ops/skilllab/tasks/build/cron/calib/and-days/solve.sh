#!/bin/sh
# Calibration partial: the reference that requires both day of month and day of week (AND, not cron's OR).
cp /solution/cronnext.py /workspace/cronnext.py
sed -i 's/return (a or b) if dom_r and dow_r/return (a and b) if dom_r and dow_r/' /workspace/cronnext.py
grep -q 'return (a and b)' /workspace/cronnext.py
