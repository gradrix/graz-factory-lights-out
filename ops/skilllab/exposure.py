"""Audit direct Pi reads. Exact delivery before another assistant turn cannot establish adherence."""
import hashlib
import json
import re
from collections import Counter, defaultdict


def assets(trial, arm):
    """Match the actual bytes used for comparison against the cell's frozen revision."""
    if __package__:
        from .evidence import digest
    else:
        from evidence import digest
    cell = next((p for p in list(trial.parents)[:4] if p.parent.name == 'runs'), None)
    if not cell:
        return None
    root = cell.parent.parent.resolve()
    try:
        meta = json.loads((cell / 'cell.json').read_bytes())
        inputs = json.loads((cell / 'inputs.json').read_bytes())
        if inputs['arm'] != arm or meta['arm'] != arm:
            return None
        files, trees = {}, []
        for raw in meta['skills'].split():
            folder = root.parent / raw
            if folder.is_symlink() or not folder.resolve().is_relative_to(root):
                return None
            tree = []
            for item in sorted(folder.rglob('*')):
                if item.is_symlink():
                    return None
                if item.is_file() and '__pycache__' not in item.parts:
                    name = str(item.relative_to(folder))
                    path = f'/root/.agents/skills/{folder.name}/{name}'
                    if path in files:
                        return None
                    files[path] = item.read_bytes()
                    tree.append((name, hashlib.sha256(files[path]).hexdigest()))
            if not files.get(f'/root/.agents/skills/{folder.name}/SKILL.md'):
                return None
            trees.append(digest(tree))
        return files if files and digest(trees) == inputs['revision'] else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return None


def _state(group, tool, expected, last):
    if [kind for kind, _, _ in group] != ['tool_execution_start', 'tool_execution_end', 'message_end']:
        return 'unknown'
    end, msg = group[1][2], group[2][2]
    if end.get('toolName') != tool or msg.get('toolName') != tool:
        return 'unknown'
    if end.get('isError') is True or msg.get('isError') is True:
        return 'error'
    if end.get('isError') is not False or msg.get('isError') is not False:
        return 'unknown'
    content = msg.get('content')
    result = end.get('result')
    if not isinstance(result, dict) or result.get('content') != content:
        return 'unknown'
    match content:
        case [{'type': 'text', 'text': str(text)}]:
            try:
                data = text.encode()
            except UnicodeEncodeError:
                return 'unknown'
            if data != expected:
                return 'partial_or_different'
            return 'exact' if group[-1][1] < last else 'no_following_turn'
    return 'unknown'


def _response(message):
    if message.get('role') != 'assistant' or message.get('stopReason') not in ('stop', 'length', 'toolUse'):
        return False
    content = message.get('content')
    if not isinstance(content, list):
        return False
    for block in content:
        match block:
            case {'type': 'text', 'text': str(text)} if text.strip():
                return True
            case {'type': 'toolCall', 'name': str(name)} if name.strip():
                return True
    return False


def audit(trial, files):
    """Only state counts leave the log. Unknown evidence stays separate from a negative observation."""
    unavailable = dict(skill_read_verified=None, skill_read_audit=None)
    if not files:
        return unavailable
    groups = defaultdict(list)
    last = -1
    try:
        with (trial / 'agent/pi.txt').open('rb') as log:
            for i, line in enumerate(log):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # Pi also prints status lines
                if not isinstance(event, dict):
                    continue
                kind = event.get('type')
                if kind == 'message_end':
                    event = event.get('message')
                    if not isinstance(event, dict):
                        continue
                    if _response(event):
                        last = i
                    if event.get('role') != 'toolResult':
                        continue
                elif kind not in ('tool_execution_start', 'tool_execution_end'):
                    continue
                key = event.get('toolCallId')
                if isinstance(key, str) and key:
                    groups[key].append((kind, i, event))
    except OSError:
        return unavailable
    counts = dict(entry=Counter(), dependency=Counter())
    for group in groups.values():
        for kind, _, start in group:
            args = start.get('args')
            if kind != 'tool_execution_start' or not isinstance(args, dict):
                continue
            tool = start.get('toolName')
            path = args.get('path') if tool == 'read' else None
            if tool == 'bash':
                match = re.fullmatch(r'cat (/[a-zA-Z0-9._~/+-]+)', str(args.get('command', '')).strip())
                path = match[1] if match else None
            if isinstance(path, str) and path in files:
                bucket = 'entry' if path.split('/')[5:] == ['SKILL.md'] else 'dependency'
                counts[bucket][_state(group, tool, files[path], last)] += 1
    verified = bool(counts['entry']['exact'])
    if not verified and (last < 0 or counts['entry']['unknown']):
        verified = None
    return dict(skill_read_verified=verified, skill_read_audit=counts)
