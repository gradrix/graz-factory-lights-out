"""One disposable Pi attempt. Only the normal atom queue can integrate a proposal."""
import hashlib
import os
from pathlib import Path
import tempfile

from gflo import atoms, code_graph
from gflo.budget import Budget
from gflo.environment import EnvironmentStore
from gflo.prepare import prepare, validate_project
from gflo.sandbox import Sandbox
from gflo.worker import ModelWorker, skill_prompt
from solo import solve, NeedsPlan


def proposal(root, repo, files, request):
    changes, tests, seen = {}, {}, set()
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ('__pycache__', '.pytest_cache')]
        if any((Path(folder)/d).is_symlink() for d in dirs):
            raise NeedsPlan('linked directory')
        for name in names:
            path = Path(folder)/name
            key = path.relative_to(root).as_posix()
            if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
                    or path.stat().st_size > max(atoms.FILE_BYTES, len(files.get(key, '').encode()))):
                raise NeedsPlan('unsafe or oversized file')
            seen.add(key)
            content = path.read_bytes().decode()
            if content == files.get(key):
                continue
            target = repo/key
            if (not key.endswith('.py') or name == 'conftest.py' or '\x00' in content
                    or any(p.startswith('.') for p in Path(key).parts)
                    or target.resolve() != target or (key not in files and target.exists())):
                raise NeedsPlan('outside source scope')
            if key.startswith('tests/'):
                if key in files:
                    raise NeedsPlan('existing test changed')
                tests[key] = content
            elif name.startswith('test_') or name.endswith('_test.py'):
                raise NeedsPlan('outside test scope')
            else:
                changes[key] = content
            if len(changes) > atoms.MAX_FILES or len(tests) > 1:
                raise NeedsPlan('multiple atoms needed')
    if files.keys() - seen or len(tests) != 1 or not changes:
        raise NeedsPlan('incomplete proposal')
    test, code = tests.popitem()
    if not code.endswith('\n'):
        code += '\n'
    atom = dict(id='direct', files=sorted(changes), behaviour=request, test_path=test, test_code=code,
                read=[], max_lines=sum(len(v.splitlines()) + len(files.get(k,'').splitlines()) for k,v in changes.items()))
    plan = dict(acceptance=[request], atoms=[atom], not_covered=[])
    if atoms.check_atoms(plan, repo):
        raise NeedsPlan('invalid atom')
    hashes = {k: hashlib.sha256(files[k].encode()).hexdigest() if k in files else None for k in changes}
    return plan, dict(files=changes, before=hashes, test=test, sha256=hashlib.sha256(code.encode()).hexdigest())


def attempt(repo, request, config, store, record):
    files, omitted, graph = code_graph.snapshot(repo, request)
    if (omitted or len(files) != graph['eligible'] or 'deploy.json' in files
            or not any(k.startswith('tests/') and Path(k).name.startswith('test_') for k in files)
            or not any(k.endswith('.py') and not k.startswith('tests/') for k in files)):
        raise NeedsPlan('requires project planning')
    budget = Budget.from_config(config)
    reserve = budget.remaining() / 2 if budget else 0

    def checkpoint():
        if budget and budget.remaining() < reserve:
            raise NeedsPlan('planning time reserved')

    box = Sandbox()
    environments = EnvironmentStore(store)
    validate_project(environments, "python-project", repo)
    box.bind(prepare(environments, 'python-project', project=repo))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for key, content in files.items():
            (root/key).parent.mkdir(parents=True, exist_ok=True)
            (root/key).write_text(content)
        solve(ModelWorker(config, box), root, request, record, skill_prompt(config),
              turn_limit=atoms.MAX_TURNS, checkpoint=checkpoint)
        try:
            return proposal(root, repo, files, request)
        except (UnicodeError, OSError, RuntimeError) as exc:
            raise NeedsPlan('unreadable proposal') from exc
