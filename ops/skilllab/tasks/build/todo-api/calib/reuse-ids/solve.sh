#!/bin/sh
# Calibration partial: the reference that does not save the id counter (after a restart ids follow the largest kept one).
cp /solution/server.py /workspace/server.py
sed -i "s/            return json.load(f)/            d = json.load(f); d['next'] = max([t['id'] for t in d['todos']], default=0) + 1; return d/" /workspace/server.py
grep -q "d\['next'\] = max" /workspace/server.py
