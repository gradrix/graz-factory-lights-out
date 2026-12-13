"""An atom's test files are its specification: the candidate may not change it (gflo/atoms.py).

Runs inside the verification sandbox: python /acceptance/guard.py (reads /acceptance/atom.json).
"""
import hashlib
import json
from pathlib import Path
import sys

atom = json.loads(Path('/acceptance/atom.json').read_text())
for path, digest in atom['files'].items():
    test = Path('/workspace') / path
    if not test.is_file() or hashlib.sha256(test.read_bytes()).hexdigest() != digest:
        sys.exit(f'{path} was changed or removed: it is the specification of this step and must stay as given')
print('specification unchanged: ' + ', '.join(atom['files']))
