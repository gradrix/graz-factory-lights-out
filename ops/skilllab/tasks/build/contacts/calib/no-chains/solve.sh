#!/bin/sh
# Calibration partial: the reference matching by email only (no phone matching, so no chains through phones).
cp /solution/contacts.py /workspace/contacts.py
sed -i "s/        for key in (('e', r\['email'\]), ('p', r\['phone'\])):/        for key in (('e', r['email']),):/" /workspace/contacts.py
grep -q "for key in (('e', r\['email'\]),):" /workspace/contacts.py
