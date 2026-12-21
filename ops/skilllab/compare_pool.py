"""Presentation-only comparisons. Never used to choose winners or promote skills."""
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import threading

CACHE = OrderedDict()
LOCK = threading.Lock()


def comparisons(lab, rows, arms):
    # Exclude trial logs, exception text, sample IDs and all unscored metadata.
    keys = ('task', 'arm', 'skill_opened', 'skill_read_verified', *lab.METRICS)
    groups = {}
    for row in rows:
        groups.setdefault(row['arm'], []).append({k: row[k] for k in keys if k in row})
    source = hashlib.sha256(Path(lab.__file__).read_bytes()).hexdigest()
    result, missing = {}, {}
    for arm in arms:
        sample = groups.get('none', []) + (groups.get(arm, []) if arm != 'none' else [])
        key = hashlib.sha256(json.dumps([source,arm,sample], sort_keys=True).encode()).digest()
        with LOCK:
            if key in CACHE:
                result[arm] = CACHE[key]
                CACHE.move_to_end(key)
            else:
                missing[arm] = key
    if missing:
        batch = {a: groups.get(a, []) for a in ('none', *missing)}

        def local():
            return {a: lab.compare(batch['none'] + (batch[a] if a != 'none' else []), a) for a in missing}

        def decode(value):
            if (not isinstance(value,dict) or set(value) != set(missing)
                    or any(v['arm'] != a or v['base'] != 'none' or set(v['metrics']) != set(lab.METRICS)
                           for a,v in value.items())):
                raise ValueError('incompatible comparison')
            return value

        if len(missing) > 1:
            from gflo.cpu_pool import dispatch
            calculated = dispatch('comparison',dict(groups=batch, arms=list(missing), digest=source), local, decode)
        else:
            calculated = local()
        with LOCK:
            for arm, key in missing.items():
                result[arm] = CACHE[key] = calculated[arm]
            while len(CACHE) > 256:
                CACHE.popitem(last=False)
    return [result[a] for a in arms]
