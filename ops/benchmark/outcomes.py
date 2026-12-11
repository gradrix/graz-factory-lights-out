"""Sealed behavioral outcomes for externally delivered factory candidates.

This scorer never invokes a model, merges, or deploys. The ordinary request/engine
and trusted delivery shell own those actions. Private fixture specifications contain
exactly five items: id, request, base, reference, wrong, probe (absolute paths).
A probe is trusted Python accepting CANDIDATE and printing one JSON object with
passed and collateral booleans. Keep probes/controls outside every model mount.
Run this controller on the rig, or in a trusted Docker controller with Docker CLI;
never mount its private suite or Docker socket in candidate execution containers.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def digest(path):
    """Content identity, including relative names and executable bits; no symlinks."""
    path = Path(path).resolve()
    files = [path] if path.is_file() else sorted(p for p in path.rglob('*') if '.git' not in p.relative_to(path).parts)
    h = hashlib.sha256()
    for p in files:
        if p.is_symlink():
            raise ValueError(f'symlink forbidden in sealed input: {p}')
        if p.is_file():
            name = p.name if path.is_file() else p.relative_to(path).as_posix()
            data = p.read_bytes()
            h.update(json.dumps([name, p.stat().st_mode & 0o111, len(data)]).encode() + b'\0' + data)
    return h.hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def freeze(spec, out):
    if Path(out).exists():
        raise ValueError('frozen manifest already exists')
    specification = json.loads(Path(spec).read_text())
    items = specification['items']
    if len(items) != 5 or len({i['id'] for i in items}) != 5:
        raise ValueError('exactly five distinct requests required')
    frozen = []
    for item in items:
        row = {'id': item['id']}
        for field in ('request', 'base', 'reference', 'wrong', 'probe'):
            p = Path(item[field])
            if not p.is_absolute() or not p.exists() or p.is_symlink():
                raise ValueError(f'invalid {field}: {p}')
            row[field] = str(p.resolve())
            row[field + '_sha256'] = digest(p)
        bases = [Path(row[k]) for k in ('base', 'reference', 'wrong')]
        if any(Path(row['probe']).is_relative_to(p) or Path(row['request']).is_relative_to(p) for p in bases):
            raise ValueError('request and probe must be outside candidate trees')
        frozen.append(row)
    manifest = {'schema': 1, 'scorer_sha256': digest(Path(__file__)), 'environment': specification.get('environment', {}), 'items': frozen}
    write(out, manifest)
    return manifest


def load(manifest):
    value = json.loads(Path(manifest).read_text())
    if value['scorer_sha256'] != digest(Path(__file__)):
        raise ValueError('scorer changed after freeze')
    for item in value['items']:
        for field in ('request', 'base', 'reference', 'wrong', 'probe'):
            if digest(item[field]) != item[field + '_sha256']:
                raise ValueError(f'frozen {item["id"]}/{field} changed')
    return value


def probe(item, candidate, timeout=180):
    start = time.monotonic()
    try:
        result = subprocess.run([sys.executable, item['probe'], str(Path(candidate).resolve())],
                                capture_output=True, text=True, timeout=timeout)
        value = json.loads(result.stdout)
        if result.returncode or type(value.get('passed')) is not bool or type(value.get('collateral')) is not bool:
            raise ValueError('invalid probe result or nonzero exit')
        return dict(value, scored=True, probe_seconds=time.monotonic() - start)
    except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
        return {'scored': False, 'passed': False, 'collateral': None, 'error': str(exc),
                'probe_seconds': time.monotonic() - start}


def calibrate(manifest, out):
    rows = []
    for item in load(manifest)['items']:
        results = {control: probe(item, item[field]) for control, field in
                   [('reference', 'reference'), ('no_change', 'base'), ('wrong', 'wrong')]}
        valid = all(v['scored'] for v in results.values()) and results['reference']['passed'] and not results['reference']['collateral']
        valid = valid and not results['no_change']['passed'] and not results['wrong']['passed']
        rows.append({'id': item['id'], 'valid': valid, 'controls': results})
    value = {'manifest_sha256': digest(manifest), 'valid': all(r['valid'] for r in rows), 'items': rows}
    write(out, value)
    return value


def export(manifest, calibration, out):
    value = load(manifest)
    controls = json.loads(Path(calibration).read_text())
    if controls.get('manifest_sha256') != digest(manifest) or controls.get('valid') is not True:
        raise ValueError('successful calibration for this frozen manifest required')
    # Only these paths go to the factory/model. Never hand it the manifest itself.
    public = {'manifest_sha256': digest(manifest), 'items': [
        {k: i[k] for k in ('id', 'request', 'base', 'base_sha256')} for i in value['items']]}
    write(out, public)
    return public


def score(manifest, calibration, item_id, candidate, receipt, out):
    export(manifest, calibration, Path(out).with_suffix('.inputs.json'))
    item = next(i for i in load(manifest)['items'] if i['id'] == item_id)
    delivery = json.loads(Path(receipt).read_text())
    if delivery.get('arm') not in ('local', 'hybrid', 'frontier-only'):
        raise ValueError('unknown comparison arm')
    candidate_sha = digest(candidate)
    if delivery.get('candidate_sha256') != candidate_sha:
        raise ValueError('delivery receipt does not identify scored candidate')
    result = probe(item, candidate)
    delivered = all(delivery.get(k) is True for k in ('merged', 'trusted_checks', 'final_e2e'))
    delivered = delivered and type(delivery.get('deployment_required')) is bool
    delivered = delivered and (not delivery.get('deployment_required') or delivery.get('deployed') is True)
    value = dict(result, id=item_id, manifest_sha256=digest(manifest), candidate_sha256=candidate_sha,
                 delivery=delivery, useful_delivery=bool(delivered and result['scored'] and result['passed'] and not result['collateral']),
                 false_completion=bool(delivery.get('claimed_complete') and result['scored'] and not (delivered and result['passed'] and not result['collateral'])))
    write(out, value)
    return value


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    for name, args in [('freeze', ['spec', 'out']), ('calibrate', ['manifest', 'out']),
                       ('export', ['manifest', 'calibration', 'out']),
                       ('score', ['manifest', 'calibration', 'item_id', 'candidate', 'receipt', 'out'])]:
        s = sub.add_parser(name)
        for arg in args:
            s.add_argument(arg)
    args = vars(p.parse_args())
    command = args.pop('command')
    value = globals()[command](**args)
    print(json.dumps(value))
    if command == 'calibrate' and not value['valid']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
