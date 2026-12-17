"""Per-attempt loop detection. Keep signatures, never tool payloads or reasoning."""
from collections import deque
import hashlib
import json
import time

from . import gpu_turn


class Progress:
    def __init__(self, record):
        self.record = record
        self.recent = deque(maxlen=6)
        self.tokens = 0
        self.last = time.monotonic() - gpu_turn.paused()
        self.truncated = False
        self.prompt = None

    def observe(self, name, args, result):
        # Successful edits and arbitrary shell scripts may have invisible effects.
        if (result.get('written') or (name == 'bash' and result.get('exit_code') == 0)):
            self.recent.clear()
            self.last = time.monotonic() - gpu_turn.paused()
            self.tokens = 0
            return
        digest = hashlib.sha256(json.dumps([name,args,result],sort_keys=True).encode()).digest()
        fresh = digest not in self.recent
        if fresh:
            self.last = time.monotonic() - gpu_turn.paused()
            self.tokens = 0
        self.recent.append(digest)
        n = len(self.recent)
        sequence = tuple(self.recent)
        if fresh or n < 3:
            return
        if n < 5 and len(set(sequence)) > 1:
            return
        if n >= 5 and sequence[2:] != sequence[:-2]:
            return
        action = 'handoff' if n == 6 else 'reconsider'
        seconds = round(time.monotonic() - gpu_turn.paused() - self.last, 1)
        self.record(dict(event='progress',action=action,tool=name,observations=n,
                         active_s=seconds,tokens=self.tokens,prompt_tokens=self.prompt))
        result['guidance'] = (f'No new evidence from repeated actions ({seconds}s, {self.tokens} recorded tokens). '
                              'Change approach, check the original requirement or report the blocker.')
        return action

    def response(self, reply):
        usage = reply.get('usage') or {}
        self.tokens += usage.get('total_tokens') or 0
        self.prompt = usage.get('prompt_tokens')
        if reply['choices'][0].get('finish_reason') != 'length':
            return
        self.record(dict(event='truncated', completion_tokens=usage.get('completion_tokens'),
                         prompt_tokens=self.prompt, retry=not self.truncated))
        if self.truncated:
            return 'handoff'
        self.truncated = True
        return 'retry'


RECOVER = ('The last generation reached the context boundary. No partial tool action was executed. '
           'Inspect the existing work and take one concrete next step or report a blocker.')
