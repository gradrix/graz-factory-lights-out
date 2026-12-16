"""Isolated Codex execution, shared by hosted control roles and the frontier coder.

The controller owns acceptance and review. Codex receives only a clean workspace,
private ephemeral login copy and frozen dependencies; never the request ledger.
"""
import json
import os
import signal
from pathlib import Path
import subprocess
import tempfile
import uuid

from .budget import Budget
from . import gpu_turn

LAUNCHER = Path(__file__).resolve().parents[1] / 'ops/factory/hosted_call.sh'


def launch(prompt, workspace, out, *, model, reasoning='medium', timeout=300, readonly=True,
           image='python:3.12', dependencies=None):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    prompt_file = out / 'prompt.txt'
    prompt_file.write_text(prompt)
    command = [str(LAUNCHER), str(Path(workspace).resolve()), str(out), str(prompt_file),
               model.removeprefix('codex:'), reasoning, str(max(1, int(timeout))),
               'ro' if readonly else 'rw', image, str(dependencies or '')]
    gpu_turn.step_aside()  # Hosted inference uses no local GPU. Local calls rejoin at their safe point.
    process = subprocess.Popen(command, start_new_session=True)
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise InterruptedError('hosted invocation terminated')
    signal.signal(signal.SIGTERM, interrupted)
    try:
        process.wait(timeout=timeout + 10)
    except BaseException:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        raise
    finally:
        signal.signal(signal.SIGTERM, previous_term)
    if not (out / 'meta.json').exists():
        raise RuntimeError(f'Hosted launcher exited {process.returncode} before producing metadata; infrastructure failed, usage unknown')
    meta = json.loads((out / 'meta.json').read_text())
    meta['text'] = (out / 'last.md').read_text() if (out / 'last.md').exists() else ''
    return meta


def reported_usage(out):
    """Recover completed-turn usage after interruption; missing fields stay unknown."""
    turns = []
    try:
        with (Path(out) / 'events.jsonl').open() as events:
            for line in events:
                event = json.loads(line)
                if event.get('type') == 'turn.completed':
                    turns.append(event.get('usage') or {})
    except (OSError, ValueError, TypeError):
        return None
    if not turns:
        return None
    fields = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens')
    return {key: sum(t[key] for t in turns) if all(type(t.get(key)) is int for t in turns) else None
            for key in fields}


class HostedClient:
    def __init__(self, config, sandbox=None, *, launcher=launch):
        if config.get('mode', 'local') not in ('hybrid', 'frontier-only'):
            raise ValueError('Hosted execution requires hybrid or frontier-only mode')
        self.config = dict(config)
        self.sandbox = sandbox
        self.launcher = launcher
        self.budget = Budget.from_config(config)
        self.observe = lambda *a, **kw: None

    def set_observer(self, observer):
        self.observe = observer
        if self.sandbox:
            self.sandbox.observe = observer

    def execute(self, prompt, workspace, out, *, model=None, timeout=300, readonly=True):
        model = model or self.config['model']
        budget = self.budget
        if budget and budget.path.is_relative_to(Path(workspace).resolve()):
            raise ValueError('request budget must stay outside the model workspace')
        call = budget.reserve(model, self.config.get('factory_role')) if budget else None
        result = None
        error = None
        try:
            if budget:
                timeout = min(timeout, budget.remaining())
            environment = getattr(self.sandbox, 'environment', None)
            result = self.launcher(prompt, workspace, out, model=model,
                reasoning=self.config.get('reasoning', 'medium'), timeout=timeout, readonly=readonly,
                image=environment.image if environment else self.config.get('hosted_image', 'python:3.12'),
                dependencies=environment.dependencies if environment else None)
            if result['status'] != 'done':
                raise RuntimeError('Hosted execution ' + result['status'] + ': ' + str(result.get('error', '')))
            return result
        except BaseException as exc:
            error = type(exc).__name__ + ': ' + str(exc)
            raise
        finally:
            if budget:
                budget.finish(call, result.get('usage') if result else reported_usage(out), error)

    def request(self, path, body=None, timeout=300, **kwargs):
        if body is None or path != '/v1/chat/completions':
            raise ValueError('Hosted roles accept chat completions only')
        if not body.get('model', '').startswith('codex:'):
            from .worker import ModelWorker
            return ModelWorker(self.config, self.sandbox).request(path, body, timeout=timeout, **kwargs)
        with tempfile.TemporaryDirectory(prefix='gflo-role-') as workspace:
            root = Path(self.config.get('hosted_state', Path(self.config.get('budget_file', '.gflo/budget.json')).parent / 'hosted'))
            out = root / uuid.uuid4().hex
            prompt = ('Return only the requested JSON object. No tools, file edits or external research.\n'
                      + json.dumps(body['messages']))
            original = self.config
            self.config = dict(original, reasoning=body.get('reasoning_effort', original.get('reasoning', 'medium')))
            try:
                result = self.execute(prompt, workspace, out, model=body['model'], timeout=timeout)
            finally:
                self.config = original
        return {'choices': [{'message': {'content': result['text']}}], 'usage': result.get('usage')}


class CodexWorker(HostedClient):
    def __call__(self, workspace, task, previous, attempt):
        from .environment import runtime_context
        from .worker import skill_prompt, diagnostic_registry
        self.sandbox.cleanup(workspace)
        diagnostics = diagnostic_registry(self.config, workspace, Path(workspace).parent / 'diagnostics-cache')
        prompt = ('Implement the objective in /workspace. Inspect existing files, preserve unrelated behavior, '
                  'add regression tests. Dependencies are frozen; do not install packages, use network, commit, '
                  'or claim controller acceptance. Leave your edits in the workspace.\n'
                  + task['objective'] + '\n' + runtime_context(task) + skill_prompt(self.config)
                  + '\nAcceptance commands: ' + json.dumps(task['checks'])
                  + '\nPrevious attempt evidence: ' + json.dumps(previous))
        if diagnostics:
            prompt += ('\nApproved external diagnostic targets: ' + json.dumps(diagnostics.targets) +
                       '\nTo request an observation and continue implementation, return ONLY {"diagnose":"TARGET_ID"}. '
                       'At most two observations. The controller will return status/body-match/error evidence, never credentials '
                       'or raw application data. This describes the declared external target and time, not your candidate deployment.')
        observations, usages = [], []
        while True:
            result = self.execute(prompt, workspace, Path(workspace).parent / 'attempts' / str(attempt) / 'hosted' / uuid.uuid4().hex,
                                  timeout=self.config.get('hosted_timeout', 1800), readonly=False)
            usages.append(result.get('usage'))
            try:
                action = json.loads(result['text'])
            except (TypeError, ValueError):
                action = None
            if not diagnostics or not isinstance(action, dict) or set(action) != {'diagnose'}:
                break
            if len(observations) >= 2:
                raise RuntimeError('hosted worker exhausted bounded diagnostics without finishing implementation')
            from .budget import Budget
            budget = Budget.from_config(self.config)
            target = action['diagnose']
            evidence = (diagnostics.probe(target, timeout=min(10, budget.remaining()) if budget else 10)
                        if isinstance(target, str) and target in diagnostics.targets else
                        {'error': 'unknown diagnostic target ID; use the approved target list'})
            observations.append(evidence)
            prompt += '\nTrusted diagnostic observation: ' + json.dumps(evidence) + '\nContinue implementation using this evidence.'
        usage = usages[0]
        if len(usages) > 1:
            usage = None if any(u is None for u in usages) else {
                key: sum(u[key] for u in usages) if all(type(u.get(key)) in (int, float) for u in usages) else None
                for key in set().union(*(u.keys() for u in usages))}
        return {'summary': result['text'], 'usage': usage, 'diagnostics': observations}


def client_for(role, config):
    from .worker import ModelWorker
    config = dict(config, factory_role=role)
    return HostedClient(config) if config['model'].startswith('codex:') else ModelWorker(config, None)
