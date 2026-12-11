"""Role slots and factory mode (unit 26a, product decision 006): who fills each role of a request.

A factory config may carry `mode` (`local`, the default, or `hybrid`) and `roles`, a map from role to a registry
model name (served by the rig's router) or a hosted master `codex:<model>` (hybrid only; Codex CLI, decision 006).
Roles left out fall back to today's keys: `model` for every role, `review_model` for qa, so configs written before
this unit resolve to today's behaviour. Each local slot runs at its registry reasoning level (as the benchmark measured
it; the issue loop's qwen4-35b refused the base level "medium", 2026-12-10).

  resolve(config, registry) -> {role: Slot}
  role_config(config, registry, role) -> the worker config for one local role (model and reasoning set)
"""
from dataclasses import dataclass

ROLES = ('intent', 'planner', 'coder', 'qa', 'researcher')
MODES = ('local', 'hybrid')
HOSTED = 'codex:'


class ModeError(ValueError):
    pass


@dataclass(frozen=True)
class Slot:
    role: str
    kind: str          # 'local' (registry model on the rig) or 'hosted' (frontier master)
    model: str
    reasoning: str | None = None


def resolve(config, registry):
    mode = config.get('mode', 'local')
    if mode not in MODES:
        raise ModeError(f'unknown mode {mode!r}; known: {", ".join(MODES)}')
    roles = config.get('roles') or {}
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise ModeError(f'unknown role(s) {", ".join(sorted(unknown))}; known: {", ".join(ROLES)}')
    slots = {}
    for role in ROLES:
        name = roles.get(role) or (config.get('review_model') if role == 'qa' else None) or config.get('model')
        if not name:
            raise ModeError(f'role {role} has no model: set roles.{role} or model')
        if name.startswith(HOSTED):
            if mode != 'hybrid':
                raise ModeError(f'role {role} names hosted master {name!r}, allowed only in hybrid mode (mode is {mode})')
            if not name[len(HOSTED):]:
                raise ModeError(f'role {role}: hosted master needs a model after {HOSTED!r}')
            slots[role] = Slot(role, 'hosted', name[len(HOSTED):])
            continue
        if name not in registry['models']:
            raise ModeError(f'role {role}: unknown model {name!r}; registry has {", ".join(registry["models"])}')
        level = registry['models'][name].get('reasoning', config.get('reasoning', 'medium'))
        slots[role] = Slot(role, 'local', name, level)
    return slots


def role_config(config, registry, role):
    slots = resolve(config, registry)
    slot = slots[role]
    if slot.kind != 'local':
        raise ModeError(f'role {role} is the hosted master {slot.model!r}; it has no local worker config')
    out = {k: v for k, v in config.items() if k not in ('mode', 'roles', 'review_model', 'review_reasoning')}
    out.update(model=slot.model, reasoning=slot.reasoning)
    qa = slots['qa']  # the coder's reviewer is the qa slot; a hosted qa reviews outside the worker
    if role == 'coder' and qa.kind == 'local':
        # always the reviewer's own level: unset, review.py falls back to "medium", which qwen4-35b refuses (first
        # live change build, control-plane#1, 2026-12-11)
        out.update(review_model=qa.model, review_reasoning=qa.reasoning)
    return out
