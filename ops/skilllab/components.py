"""Generate named Pi arms for a bundle and its component controls."""
from pathlib import Path
import json


def variants(name, dirs):
    arms = {name: dirs}
    if len(dirs) < 2:
        return arms
    if len({Path(d).name for d in dirs}) != len(dirs):
        raise ValueError('Ambiguous component names')
    for d in dirs:
        arms[f'{name}-only-{Path(d).name}'] = [d]
        if len(dirs) > 2:
            arms[f'{name}-without-{Path(d).name}'] = [x for x in dirs if x != d]
    return arms


def registry():
    arms = json.loads(Path(__file__).with_name('arms.json').read_text())['arms']
    for name, dirs in list(arms.items()):
        if len(dirs) > 1:
            arms.update(variants(name, dirs))
    return arms


if __name__ == '__main__':
    import sys
    print('\n'.join(registry()[sys.argv[1]]))
