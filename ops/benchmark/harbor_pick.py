"""Fixed task subsets of a downloaded Harbor dataset (unit 25): N task names in sha256(SEED + folder) order, optionally
only tasks whose task.toml [metadata] category is one of CATEGORIES. The same arguments give the same tasks on every run,
and a larger N extends a smaller one (a prefix), so a calibration subset is part of the full subset.

    harbor_pick.py DATASET_DIR N [--seed unit25] [--category feature,bugfix] [--skip K]
"""
import argparse
import hashlib
import os
import tomllib


def pick(directory, n, seed='unit25', categories=None, skip=0):
    names = []
    for folder in sorted(os.listdir(directory), key=lambda t: hashlib.sha256((seed + t).encode()).hexdigest()):
        path = os.path.join(directory, folder, 'task.toml')
        if not os.path.exists(path):
            continue
        with open(path, 'rb') as f:
            task = tomllib.load(f)
        if categories and task.get('metadata', {}).get('category') not in categories:
            continue
        names.append(task['task']['name'])
    return names[skip:skip + n]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('directory')
    parser.add_argument('n', type=int)
    parser.add_argument('--seed', default='unit25')
    parser.add_argument('--category', default='')
    parser.add_argument('--skip', type=int, default=0)
    args = parser.parse_args()
    print(' '.join(pick(args.directory, args.n, args.seed, set(filter(None, args.category.split(','))), args.skip)))
