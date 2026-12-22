"""Role slots and factory mode (unit 26a, product decision 006): who fills each role of a request.

A factory config may carry `mode` (`local`, the default, or `hybrid`, `frontier-only`) and `roles`, a map from role to a registry
model name (served by the rig's router) or a hosted master `codex:<model>` (hybrid/frontier-only; Codex CLI, decision 006).
Roles left out fall back to today's keys: `model` for every role, `review_model` for qa, so configs written before
this unit resolve to today's behaviour. Each local slot runs at its registry reasoning level (as the benchmark measured
it; the issue loop's qwen4-35b refused the base level "medium", 2026-12-10).

  resolve(config, registry) -> {role: Slot}
  role_config(config, registry, role) -> the worker/client config for one role (model and reasoning set)
"""
from dataclasses import dataclass

ROLES = ('intent', 'planner', 'coder', 'qa', 'researcher', 'test_designer', 'test_reviewer')
MODES = ('local', 'hybrid', 'frontier-only')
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
    if set(config.get('role_skills', {})) - set(ROLES):
        raise ModeError('role_skills contains an unknown role')
    slots = {}
    for role in ROLES:
        name = roles.get(role) or (config.get('review_model') if role == 'qa' else None) or config.get('model')
        if not name:
            raise ModeError(f'role {role} has no model: set roles.{role} or model')
        if name.startswith(HOSTED):
            if mode == 'local':
                raise ModeError(f'role {role} names hosted master {name!r}, allowed only in hybrid mode (mode is {mode})')
            if not name[len(HOSTED):]:
                raise ModeError(f'role {role}: hosted master needs a model after {HOSTED!r}')
            slots[role] = Slot(role, 'hosted', name[len(HOSTED):])
            continue
        if mode == 'frontier-only':
            raise ModeError(f'frontier-only requires hosted role {role}')
        if name not in registry['models']:
            raise ModeError(f'role {role}: unknown model {name!r}; registry has {", ".join(registry["models"])}')
        level = (config.get('role_reasoning') or {}).get(role) or \
            registry['models'][name].get('reasoning', config.get('reasoning', 'medium'))
        slots[role] = Slot(role, 'local', name, level)
    return slots


def role_config(config, registry, role):
    slots = resolve(config, registry)
    slot = slots[role]
    out = {k: v for k, v in config.items() if k not in ('mode', 'roles', 'review_model', 'review_reasoning', 'role_reasoning')}
    if config.get('sampling') == 'recommended':  # the publisher's sampling for a local model, not greedy decoding
        out.pop('sampling')
        if slot.kind == 'local' and registry['models'][slot.model].get('sampling'):
            out['sampling'] = {k: v for k, v in registry['models'][slot.model]['sampling'].items() if k != 'source'}
    if config.get('mode', 'local') != 'local':
        out['mode'] = config['mode']
    out.update(model=('codex:' if slot.kind == 'hosted' else '') + slot.model,
               reasoning=slot.reasoning or config.get('reasoning', 'medium'))
    budgets = out.pop('role_thinking_budget', {})
    if role in budgets and slot.kind == 'local':
        cap = budgets[role]
        if type(cap) is not int or not 1 <= cap <= 24576:
            raise ModeError(f'invalid reasoning budget for {role}')
        out['thinking_budget'] = cap
    def selected(name):
        explicit = config.get('role_skills', {}).get(name, config.get('skill_file') if name == 'coder' else None)
        if explicit or slots[name].kind != 'local':
            return explicit
        source = config.get('managed_role_skills', {}).get(name)
        if source and config.get('local_skill_registry'):
            from ops.skilllab.lifecycle import active
            if active(config['local_skill_registry'], slots[name].model, source):
                return source
        return None

    skill = selected(role)
    out.pop('role_skills', None)
    out.pop('skill_file', None)
    if skill:
        out['skill_file'] = skill
    if slot.kind == 'hosted' and role == 'coder':
        out['worker'] = 'codex'
    qa = slots['qa']  # the coder's reviewer is the qa slot, including hosted per-step review
    if role == 'coder':
        # always the reviewer's own level: unset, review.py falls back to "medium", which qwen4-35b refuses (first
        # live change build, control-plane#1, 2026-12-11)
        out.update(review_model=('codex:' if qa.kind == 'hosted' else '') + qa.model,
                   review_reasoning=qa.reasoning or config.get('reasoning', 'medium'))
        reviewer = selected('qa')
        if reviewer:
            out['review_skill_file'] = reviewer
    return out
