"""Defaults for JSON and tool requests outside the role registry."""


def default_effort(model):
    # vLLM rejects medium for both served names. Preserve explicit trial settings.
    return 'high' if model in ('qwen4-35b', 'qwen4-35b-nvfp4') else 'medium'
