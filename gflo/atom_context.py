"""Small, current views of a worker's declared files. All reads use the normal scope guard."""
import json

FILE_BYTES = 256000  # shared with the Pi file tools


def schema(name, description, **types):
    return dict(type='function', function=dict(name=name, description=description, parameters=dict(
        type='object', properties={k:dict(type=v) for k,v in types.items()},
        required=list(types), additionalProperties=False)))


TOOLS = [
    schema('request_context', 'When blocked, report a missing file, interface or capability and why. '
           'One request per attempt. Finish normally. The planner sees it on failure. No access is granted.',
           need='string', evidence='string'),
    schema('symbols', 'Search Python definitions, importers and dependencies inside declared files. '
           'Use a name or short topic. An empty query lists modules. Follow pointers with lines.',query='string'),
    schema('search', 'Find a literal substring across declared files. Returns up to 20 path and line matches.',
           query='string'),
    schema('lines', 'Read up to 80 lines of a declared file from a 1-based line number. Use read for long lines.',
           path='string', start='integer'),
]


def context_request(args):
    if (not isinstance(args,dict) or set(args) != {'need','evidence'}
            or not all(isinstance(v,str) and v.strip() and len(v)<=500 for v in args.values())):
        return dict(error='Expected need and evidence, each 1 to 500 characters')
    return dict(request_context=args)


def paths(task):
    return dict.fromkeys([*task['atom']['files'], *task.get('atom_read', []), task['atom']['test_path']])


def navigate(task, read, name, args):
    if not isinstance(args, dict):
        return dict(error='Expected an object')
    if name == 'symbols':
        if set(args) != {'query'} or not isinstance(args['query'],str) or len(args['query'])>160:
            return dict(error='Expected a short query')
        from .code_graph import symbols
        files = {}
        for path in paths(task):
            if path.endswith('.py'):
                row = read(path)
                if 'text' in row:
                    files[path] = row['text']
        return dict(modules=symbols(files,args['query']),scope='declared files only')
    if name == 'lines':
        start = args.get('start')
        if (set(args) != {'path','start'} or type(start) is not int or start < 1
                or not isinstance(args['path'],str) or args['path'] not in paths(task)):
            return dict(error='Expected a declared path and positive integer start')
        result = read(args['path'])
        if 'error' in result:
            return result
        rows = result['text'].splitlines()
        page = []
        size = 0
        for line in rows[start-1:start+79]:
            part = line if len(line) <= 1000 else line[:1000] + '… [cut]'
            if size + len(part) > 6000:
                break
            page.append(part)
            size += len(part)
        nxt = start + len(page)
        return dict(start=start, lines=page, next_line=nxt if nxt <= len(rows) else None)
    if name != 'search' or set(args) != {'query'} or not isinstance(args['query'],str) or not 1 <= len(args['query']) <= 160:
        return dict(error='Expected a literal query of 1 to 160 characters')
    matches, unavailable = [], []
    for path in paths(task):
        result = read(path)
        if 'error' in result:
            unavailable.append(path)
            continue
        for i, line in enumerate(result['text'].splitlines(),1):
            pos = line.find(args['query'])
            if pos >= 0:
                if len(matches) == 20:
                    return dict(matches=matches, truncated=True, unavailable=unavailable)
                matches.append(dict(path=path, line=i, excerpt=line[max(0,pos-60):pos+220]))
    return dict(matches=matches, truncated=False, unavailable=unavailable)


def brief(task, read, attempt, limit):
    env = task.get('environment') or {}
    runtime = {k:env[k] for k in ('profile','runtime') if k in env}
    inventory, small = {}, {}
    for path in paths(task):
        data = read(path)
        if 'error' in data:
            inventory[path] = 'absent or inaccessible'
            continue
        text = data['text']
        inventory[path] = dict(lines=len(text.splitlines()), chars=len(text))
        if path != task['atom']['test_path'] and len(text) <= 2000:
            small[path] = text
    # The producer records a boundary, so file contents cannot spoof a delimiter.
    objective = task['objective']
    end = task.get('atom_brief_chars')
    if type(end) is int and 0 < end <= len(objective):
        objective = objective[:end]
    return (objective + '\nAttempt context: ' + json.dumps(dict(
        atom=task['atom'].get('id'), attempt=attempt, turn_limit=limit,
        verifier=runtime or 'unbound', immutable_test=task['atom']['test_path'],
        inventory=inventory, current_small_files=small), ensure_ascii=False))
