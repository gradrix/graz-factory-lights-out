"""Disposable offline calculations on scoped file snapshots. No changes survive the tool call."""
from pathlib import Path
import tempfile

from .sandbox import Sandbox, DEFAULT_IMAGE

SCHEMA = dict(type='function',function=dict(name='python',
    description='Run a short Python standard-library script offline. Relative paths refer to snapshots of '
    'declared files only. Print a concise answer. Only /tmp is writable. Nothing persists.',
    parameters=dict(type='object',properties={'code':dict(type='string')},required=['code'],additionalProperties=False)))


def execute(args, files):
    if (not isinstance(args,dict) or set(args) != {'code'} or not isinstance(args['code'],str)
            or not 0 < len(args['code'].encode()) <= 16000 or '\x00' in args['code']):
        return {'error':'Expected up to 16 KB of Python code'}
    from .cpu_pool import dispatch

    def decode(result):
        if not isinstance(result, dict):
            raise ValueError("invalid result")
        if (type(result.get("exit_code")) is not int or type(result.get("timed_out")) is not bool
                or not isinstance(result.get("output"), str)):
            raise ValueError("invalid result")
        return dict(exit_code=result["exit_code"], timed_out=result["timed_out"], output=result["output"][-4000:])

    for name in files:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts or not path.name:
            return {"error":"Invalid snapshot path"}
    return dispatch("python", dict(files=files, code=args["code"]), lambda: local(args, files), decode)


def local(args, files):
    return _run(files, Sandbox(DEFAULT_IMAGE), ['python','-B','-c',args['code']], 10)


def runtimes(config):
    """The operator may narrow the built-in catalog. No model-supplied image or mount."""
    allowed = config.get('probe_runtimes', ['python', 'node'])
    if not isinstance(allowed, list) or not all(item in ('python', 'node') for item in allowed):
        raise ValueError('probe_runtimes must be a list of python or node')
    return ['project', *dict.fromkeys(allowed)]


def project_schema(config):
    return dict(type='function',function=dict(name='project_probe',
        description='Request one offline shell run on read-only copies of declared files. Default runtime project '
                'includes prepared dependencies. Use python -m pytest -p no:cacheprovider for focused tests. '
                'Alternate runtimes are clean pinned images without project dependencies. '
                'Only installed commands work. No internet, credentials or other project files. Use /tmp for scratch. '
                'Report missing capabilities via request_context. Use check for authoritative verification.',
        parameters=dict(type='object',properties={'script':dict(type='string'),
            'runtime':dict(type='string',enum=runtimes(config))},required=['script'],additionalProperties=False)))


def project(args, files, sandbox, config=None):
    """The controller chooses the bound project sandbox. Never mount the live workspace or acceptance."""
    if (not isinstance(args,dict) or set(args)-{'script','runtime'} or not isinstance(args.get('script'),str)
            or not args['script'].strip() or len(args['script'].encode()) > 16000 or '\x00' in args['script']):
        return dict(error='Expected a nonempty script up to 16 KB and optional runtime only', decision='denied')
    runtime = args.get('runtime', 'project')
    if runtime not in runtimes(config or {}):
        return dict(error='Runtime unavailable by policy. Use request_context to explain the need.', decision='denied')
    if runtime != 'project':
        from .prepare import NODE_IMAGE
        sandbox = Sandbox(NODE_IMAGE if runtime == 'node' else DEFAULT_IMAGE)
    result = _run(files, sandbox, ['/bin/sh','-c',args['script']], 20)
    return dict(result, runtime=runtime, decision='denied' if 'error' in result else 'granted')


def _run(files, sandbox, command, timeout):
    with tempfile.TemporaryDirectory() as work:
        for name, text in files.items():
            path = Path(name)
            if path.is_absolute() or '..' in path.parts or '.git' in path.parts or not path.name:
                return {'error':'Invalid snapshot path'}
            target = Path(work)/path
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_text(text)
        result = sandbox.execute(work, command, timeout=timeout, readonly=True)
    return dict(exit_code=result['exit_code'], timed_out=result['timed_out'],output=result['output'][-4000:])
