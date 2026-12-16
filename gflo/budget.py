"""Trusted, cross-process request invocation budget. Never mounted into model containers.

A hosted CLI execution counts as one invocation, not one provider request. Tokens are
accounted when reported; there is deliberately no promise of a hard token ceiling.
"""
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import time


SUITE_RUNS, STRETCH_CAP = 20, 4 * 3600  # an attempt's time: at least 20 base-suite runs, at most 4 h


class BudgetExceeded(RuntimeError):
    pass


def hosted(model):
    return str(model or '').startswith('codex:')


class Budget:
    def __init__(self, path, *, max_calls=300, seconds=5400, attempt=None):
        """`attempt` (a run id): the wall deadline counts per attempt, the invocation cap across all attempts that
        share the file (2026-12-12: retries of one issue shared a 1.5 h deadline, so every retry after the first long
        attempt died at once). Without it the deadline is shared, as before."""
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if type(max_calls) is not int or max_calls < 1 or seconds <= 0:
            raise ValueError('request budget requires positive max_calls and seconds')
        self.attempt = None if attempt is None else str(attempt)
        with self.locked() as data:
            if not data:
                data.update(version=1, max_calls=max_calls, deadline=time.time() + seconds, calls=[])
                data.setdefault('starts', {})[''] = time.time()
            if self.attempt is not None and self.attempt not in data.setdefault('attempts', {}):
                data['attempts'][self.attempt] = time.time() + seconds
                data.setdefault('starts', {})[self.attempt] = time.time()

    def _deadline(self, data):
        """The stored deadline, moved on by the time this job's GPU lease spent paused since its start: giving the GPU
        to someone else is not the request's own time (2026-12-12: control-plane#1 and gflo#1 builds ran out of their
        1.5 h waiting behind other jobs). Ledgers written before starts were recorded keep their plain deadline."""
        base = data['attempts'][self.attempt] if self.attempt is not None else data['deadline']
        start = (data.get('starts') or {}).get(self.attempt if self.attempt is not None else '')
        if start is None:
            return base
        from gflo import gpu_turn
        return base + gpu_turn.paused_between(start, time.time())

    def stretch(self, seconds):
        """Raise this attempt's time to at least SECONDS from its start, never lower it. A repository whose suite takes
        minutes per run cannot finish a several-step request in the default 90 minutes (2026-12-13: gflo#1 and gflo#2
        ran out with 2 steps accepted, gflo's suite 5-9 min a run); the queue stretches to SUITE_RUNS base-suite runs."""
        key = self.attempt if self.attempt is not None else ''
        with self.locked() as data:
            start = (data.get('starts') or {}).get(key)
            if start is None or seconds <= 0:
                return
            floor = start + seconds
            if self.attempt is not None:
                data['attempts'][self.attempt] = max(data['attempts'][self.attempt], floor)
            else:
                data['deadline'] = max(data['deadline'], floor)
            data.setdefault('stretched', {})[key] = max(seconds, (data.get('stretched') or {}).get(key, 0))

    @classmethod
    def from_config(cls, config):
        if not config.get('budget_file'):
            return None
        limits = config.get('request_budget', {})
        return cls(config['budget_file'], max_calls=limits.get('max_calls', 300), seconds=limits.get('seconds', 5400),
                   attempt=config.get('budget_attempt'))

    @contextmanager
    def locked(self):
        with self.path.with_suffix(self.path.suffix + '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = json.loads(self.path.read_text()) if self.path.exists() else {}
            yield data
            temp = self.path.with_suffix(self.path.suffix + '.new')
            temp.write_text(json.dumps(data, indent=1) + '\n')
            temp.replace(self.path)

    def remaining(self):
        with self.locked() as data:
            left = self._deadline(data) - time.time()
            if left <= 0:
                raise BudgetExceeded('request wall deadline exhausted')
            return left

    def reserve(self, model, role=None):
        with self.locked() as data:
            if time.time() >= self._deadline(data):
                raise BudgetExceeded('request wall deadline exhausted')
            # The cap limits hosted spending: local calls are recorded but never refused (2026-12-12: control-plane#1's
            # owner round had spent 250 of 300 on the local model, so its next attempt would have died on the cap).
            if hosted(model) and sum(hosted(c.get('model')) for c in data['calls']) >= data['max_calls']:
                raise BudgetExceeded('request model invocation budget exhausted')
            index = len(data['calls'])
            data['calls'].append({'model': model, 'role': role, 'attempt': self.attempt,
                                  'started': time.time(), 'usage': None, 'status': 'incomplete'})
            return index

    def finish(self, index, usage, error=None):
        with self.locked() as data:
            data['calls'][index].update(usage=usage, status='error' if error else 'done', error=error,
                                        finished=time.time())

    @contextmanager
    def deadline(self):
        """Interrupt controller work too (lease waits, HTTP reads and CPU-only phases).

        The request controller runs on its main thread; descendants have the same
        persisted deadline and queue process groups are reaped by the engine.
        """
        import signal
        def expired(signum, frame):
            try:  # pauses since the timer was set move the deadline on: wait out the rest
                left = self.remaining()
            except BudgetExceeded:
                raise
            signal.setitimer(signal.ITIMER_REAL, max(left, .001))
        remaining = self.remaining()
        previous = signal.getsignal(signal.SIGALRM)
        timer = signal.setitimer(signal.ITIMER_REAL, 0)
        started = time.monotonic()
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            if timer[0]:
                signal.setitimer(signal.ITIMER_REAL, max(.001, timer[0] - (time.monotonic() - started)), timer[1])
