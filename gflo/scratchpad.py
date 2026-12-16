"""One disposable, offline Python calculation. No changes survive the tool call."""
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
    with tempfile.TemporaryDirectory() as work:
        for name, text in files.items():
            path = Path(name)
            target = Path(work)/path
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_text(text)
        result = Sandbox(DEFAULT_IMAGE).execute(work, ['python','-B','-c',args['code']],
                                                timeout=10,readonly=True)
    return {k:result[k] for k in ('exit_code','timed_out')} | {'output':result['output'][-4000:]}
