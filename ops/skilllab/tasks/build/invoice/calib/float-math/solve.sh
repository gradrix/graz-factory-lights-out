#!/bin/sh
# Calibration partial: the reference computing money with floats and Python round() (banker's rounding, binary error).
cp /solution/invoice.py /workspace/invoice.py
sed -i "s/net = (int(q) \* Decimal(p)).quantize(CENT, ROUND_HALF_UP)/net = Decimal(str(round(int(q) * float(p), 2)))/; s/tax = (net \* Decimal(t) \/ 100).quantize(CENT, ROUND_HALF_UP)/tax = Decimal(str(round(float(net) * float(t) \/ 100, 2)))/" /workspace/invoice.py
grep -q 'float(net)' /workspace/invoice.py
