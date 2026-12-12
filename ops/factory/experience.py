"""Curated run evidence: failure attribution and relevant observed delivery successes.

Engine 'delivered' is a claim awaiting downstream checks. Only a trusted release
event can qualify a prior run as a successful delivery example; its evidence scope
remains the checks recorded by that event, not arbitrary correctness.
"""
import json
import re
from pathlib import Path


def rows(path):
    path = Path(path).expanduser()
    if not path.exists():
        return []
    result = []
    for line in path.read_text().splitlines():
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                result.append(value)
        except ValueError:
            continue  # retain usable evidence if the final append was interrupted
    return result


def classify(entry):
    """Evidence-derived hint, not an asserted causal diagnosis. Unknown stays unknown."""
    text = json.dumps({k: entry.get(k) for k in ('error', 'failed_steps', 'repairs', 'unmet', 'checks')}).lower()
    rules = [
        ('infrastructure', 'controller', ('another factory run is active', 'wsl restarted', 'rig unreachable',
                                         'no lease', 'gpu lost', 'cuda error', 'no space left', 'process vanished')),
        ('environment', 'environment', ('modulenotfounderror', 'no matching distribution', 'needs pyproject.toml',
                                       'package is not declared', 'command not found')),
        ('contract_violation', 'coder', ('frozen environment manifest changed', 'edited pyproject.toml',
                                        'dependency manifest changed')),
        ('evaluation', 'evaluator', ('review_invalid', 'reviewer asked a question', 'no usable answer',
                                     'malformed verdict', 'omitted_files')),
        ('integration', 'controller', ('merge conflict', 'patch does not apply', 'deploy.json would be refused')),
    ]
    for category, target, markers in rules:
        if marker := next((m for m in markers if m in text), None):
            return {'category': category, 'learning_target': target, 'basis': marker,
                    'causal_status': 'hint; confirm from run evidence'}
    return {'category': 'unclassified', 'learning_target': 'unknown', 'basis': 'no discriminating recorded evidence',
            'causal_status': 'unresolved'}


def successful(path, *, query='', repo=None, limit=3):
    entries = rows(path)
    runs = {e['run']: e for e in entries if e.get('run') and e.get('event') != 'release'}
    released = {e['run']: e for e in entries if e.get('event') == 'release' and e.get('run') and
                e.get('outcome') == 'released' and e.get('evidence')}
    words = set(re.findall(r'[a-z][a-z0-9_]{2,}', query.lower()))
    ranked = []
    for run, release in released.items():
        entry = runs.get(run, {})
        objective = str(entry.get('objective', ''))
        overlap = len(words & set(re.findall(r'[a-z][a-z0-9_]{2,}', objective.lower())))
        same_repo = bool(repo and (entry.get('repo') or release.get('repo')) == repo)
        if (words or repo) and not overlap and not same_repo:
            continue
        ranked.append((2 * same_repo + overlap, release.get('at', 0),
                       {'run': run, 'repo': release.get('repo'), 'objective': objective[:1000],
                        'plan': entry.get('plan', []), 'repairs': entry.get('repairs', []),
                        'delivery_evidence': release['evidence'], 'scope': 'recorded delivery checks only'}))
    return [value for _, _, value in sorted(ranked, key=lambda x: (x[0], x[1]), reverse=True)[:limit]]
