"""One fixed offline Docker job. No network, host workspace or credentials."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import code_graph, cpu_pool


def prepare(files):
    for name, text in files.items():
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or '.git' in path.parts or not path.name:
            raise ValueError('invalid path')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def run():
    size = int.from_bytes(sys.stdin.buffer.read(4), 'big')
    if not 0 < size <= cpu_pool.LIMIT:
        raise ValueError('invalid frame')
    task = cpu_pool.unpack(sys.stdin.buffer.read(size))
    files = task.get('files', {})
    # Root owns the disposable workspace. Drop all identity-changing privileges
    # permanently before processing Python or importing project code.
    if task['kind'] == 'python':
        os.umask(0o022)
        prepare(files)
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    if task['kind'] == 'index':
        result = code_graph.index(files)
        for node in result.values():
            for field in ('docs', 'refs'):
                node[field] = sorted(node[field])
    elif task['kind'] == 'comparison':
        import hashlib
        from . import _bench
        if hashlib.sha256(Path(_bench.__file__).read_bytes()).hexdigest() != task['digest']:
            raise ValueError('comparison version mismatch')
        groups = task['groups']
        result = {a: _bench.compare(groups['none'] + (groups[a] if a != 'none' else []), a)
                  for a in task['arms']}
    elif task['kind'] == 'python':
        with tempfile.TemporaryFile() as output:
            try:
                proc = subprocess.run([sys.executable, '-B', '-c', task['code']],
                                      stdin=subprocess.DEVNULL, stdout=output,
                                      stderr=subprocess.STDOUT, timeout=10)
                status, expired = proc.returncode, False
            except subprocess.TimeoutExpired:
                status, expired = 124, True
            output.seek(max(0, output.tell()-16384))
            result = dict(exit_code=status, timed_out=expired,
                          output=output.read().decode(errors='replace')[-4000:])
    else:
        raise ValueError('unknown capability')
    packet = cpu_pool.pack(result)
    sys.stdout.buffer.write(len(packet).to_bytes(4, 'big') + packet)


if __name__ == '__main__':
    run()
