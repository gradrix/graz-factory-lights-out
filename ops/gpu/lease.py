#!/usr/bin/env python3
"""One GPU, one holder: priority leases for every GPU user on the rig (architecture decision 018, unit 28).

Classes, strictest first: interactive (the owner asked now), factory (a factory question or run, also ones the factory
asked for itself), batch (benchmarks). A ready batch LLM can earn a temporary factory turn after five minutes. A request made
from the holder's own process tree (GPU_LEASE_ID set) is granted at once as a nested lease, never above its
parent's class. Batch work gives way only at safe points: `checkpoint` releases when a stricter request waits, waits
its turn (keeping its place) and returns; a holder whose nested leases still run does not give way. A local holder
loses the lease when its process dies (pid and start time), a remote one (`acquire --ttl`) and any nested ttl lease
when it stops renewing. A failing hook keeps the grant: `run` and `acquire` then give it back, `checkpoint` keeps it.

  gpu-lease run --name NAME [--class batch] [--kind llm|media] [--wait-max S] -- COMMAND...   hold while COMMAND runs; exit = its code
  gpu-lease acquire --name NAME --class factory --ttl S [--kind K]          wait, print an id (renew within S seconds)
  gpu-lease acquire --name NAME --class C --hold-pid PID [--kind K]         wait, print an id (held while PID lives)
  gpu-lease renew ID | release ID | checkpoint [--no-wait] | status
  gpu-lease rejoin --name NAME --class C [--kind K]   a job whose lease was reaped asks again (held by the caller)

State: $GPU_LEASE_DIR (default ~/.local/state/gpu-lease), one JSON file under a flock; nothing runs between requests.
On each grant the hook $GPU_LEASE_HOOK runs with the lease kind as its argument (slice 28c: unload the router's model
before a media lease); empty means none.
"""
import argparse
import contextlib
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

CLASSES = ('interactive', 'factory', 'batch')
RANK = {name: i for i, name in enumerate(CLASSES)}
DEFAULT_LEND_AFTER = 5
ASKED_WITHIN_S = 30  # waiters poll every 2 s; one silent this long (or of an older version) is not asking for a loan
LOST = 75  # exit code when a lease or request vanished (reaped, or its parent ended)


def boot_clock():
    """Seconds since boot, suspend included: shared by every process, never set back or jumped by time sync (WSL2
    resyncs its wall clock after the host sleeps, which moved ttl expiries and time slices)."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


WALL_FIELDS = ('ts', 'seen', 'expires', 'granted', 'idle')
WALL_SINCE = 1e9  # a time above this is wall-clock (2001 on); boot time would need 31 years of uptime


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return ''


def proc_start(pid):
    """Start time of a process (clock ticks since boot), so a reused pid is not mistaken for the holder."""
    try:
        return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def pid_alive(pid, start=None):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return start is None or proc_start(pid) in (None, start)


class LeaseLost(Exception):
    pass


class HookFailed(Exception):
    """The grant stands (the caller holds the GPU) but the hook failed; the caller decides whether to keep it."""


def by_turn(entry):
    return RANK[entry['cls']], entry['ts']


def handoff_delay(holder, ready, now, slice_s, *, drained=True):
    """Seconds until eligible at a safe point, or None without a scheduled turn."""
    if any(RANK[w['cls']] < RANK[holder['cls']] or w['id'] == holder.get('loan') for w in ready):
        return 0
    peers = [w for w in ready if w['cls'] == holder['cls']]
    if not peers or not slice_s:
        return None
    # Older relays consult their bundled policy before draining. An unmarked
    # checkpoint must agree with their original quantum.
    if drained:
        if holder.get('aged'):
            slice_s = min(120, slice_s)
        elif any(w.get('aged') for w in ready):
            slice_s = min(300, slice_s)
        elif holder['cls'] == 'batch' and holder.get('kind') == 'llm' and peers[0].get('kind') == 'llm':
            slice_s = min(300, slice_s)
    return max(0, slice_s - (now - holder.get('granted', now)))


class Gpu:
    def __init__(self, root, clock=boot_clock, alive=pid_alive, hook=None, starts=proc_start, slice_s=None, boot=None,
                 lend_after=None):
        self.boot = boot_id() if boot is None else boot
        self.root = Path(root)
        # equal-class holders take turns: after holding this long, a holder gives way to an equal waiter at its next
        # safe point and goes behind it (unit 28c); 0 = never
        self.slice_s = float(os.environ.get('GPU_LEASE_SLICE', '1200')) if slice_s is None else slice_s
        # an LLM holder idle this long (waiting on a hosted model, running tests) lends the GPU to the first waiting LLM
        # job; the lender keeps its place, stays parked while idle and gets the GPU back at the borrower's next safe
        # point after its own (unit 31); 0 = never lend
        self.lend_after = float(os.environ.get('GPU_LEASE_LEND_AFTER', DEFAULT_LEND_AFTER)) if lend_after is None else lend_after
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / 'state.json'
        self.clock, self.alive, self.hook, self.starts = clock, alive, hook, starts

    @staticmethod
    def _phases(state):
        for entry in state['waiting']:
            yield entry, 'parked' if entry.get('idle') else 'queued'
        holder = state['holder']
        if holder:
            yield holder, 'idle' if holder.get('idle') else 'borrowed' if holder.get('loan') else 'held'
            for entry in holder['nested']:
                yield entry, 'nested'

    def _transitions(self, previous, reaped, state):
        """Only changes of phase. Polls and TTL renewals are deliberately silent."""
        events = []
        now = self.clock()
        for entry, phase in self._phases(state):
            lid = entry['id']
            old, since, _ = previous.pop(lid, (None, now, None))
            if phase != old:
                entry['phase_since'] = now
                events.append((entry, old, phase, since))
        for lid, (old, since, entry) in previous.items():
            events.append((entry, old, 'reaped' if lid in reaped else 'released', since))
        for entry, old, phase, since in events:
            if old in ('held', 'borrowed') and entry.get('kind') == 'llm':
                recent = state.setdefault('service', {})
                source = entry['name'].partition(':')[0]
                used, at = recent.get(source, (0, now))
                recent[source] = [min(900, used * 0.5 ** ((now-at)/900) + max(0, now-since)), now]
                if len(recent) > 128:
                    del recent[min(recent,key=lambda k: recent[k][1])]
        return [dict(at=int(time.time()), id=e['id'], name=e['name'][:120], cls=e['cls'],
                     prior=old, phase=phase, seconds=round(max(0, now - since), 2))
                for e, old, phase, since in events]

    def _record(self, events):
        # Serialized by state.lock. A full history volume must never undo a grant.
        path = self.root / 'events.jsonl'
        try:
            if path.exists() and path.stat().st_size >= 2_000_000:
                path.replace(self.root / 'events.previous')
            with path.open('a') as log:
                for event in events:
                    log.write(json.dumps(event) + '\n')
        except OSError as exc:
            say(f'cannot append scheduler history: {exc}')

    @contextlib.contextmanager
    def _state(self):
        with open(self.root / 'state.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            before = self.file.read_text() if self.file.exists() else ''
            state = json.loads(before) if before else {}
            if state.get('boot', self.boot) != self.boot:  # times count from boot: after a reboot nobody survives
                state = {}
            state.setdefault('holder', None)
            state.setdefault('waiting', [])
            state.update(clock='boottime', boot=self.boot)
            self._from_wall(state)
            previous = {e["id"]: (phase, e.get("phase_since", self.clock()), e)
                        for e, phase in self._phases(state)}
            self._reap(state)
            reaped = previous.keys() - {e["id"] for e, _ in self._phases(state)}
            yield state
            events = self._transitions(previous, reaped, state)
            after = json.dumps(state, indent=2)
            if after != before:  # read-only calls (status, should_yield, known) write nothing
                tmp = self.file.with_suffix('.tmp')
                tmp.write_text(after)
                tmp.replace(self.file)
                if events:
                    self._record(events)

    def _age_batch(self, state):
        """One ready batch LLM can compete with factory work after five minutes.

        Persist the effective class so existing polling clients agree on the
        next grant. Keep original queue order. Never interrupt a model call.
        """
        holder = state['holder'] or {}
        ready = [w for w in state['waiting'] if not w.get('idle') and not w.get('parent')]
        if holder.get('idle') or holder.get('nested') or holder.get('kind') == 'media' or holder.get('loan'):
            return
        if not self.slice_s or holder.get('aged') or any(w.get('aged') for w in ready):
            return
        if not any(w.get('cls') == 'factory' for w in [holder, *ready]):
            return
        now = self.clock()
        if now < state.get('next_batch_turn', 0):
            return
        eligible = [w for w in ready if w['cls'] == 'batch' and w.get('kind') == 'llm'
                    and now - w.get('phase_since', now) >= 300
                    and now - w.get('asked', 0) <= ASKED_WITHIN_S]
        if eligible:
            # Recent service by source counts against a burst of new jobs,
            # but can never outweigh more than five minutes of extra wait.
            recent = state.get('service', {})
            def rank(w):
                source = w['name'].partition(':')[0]
                used, at = recent.get(source, (0, now))
                return w['phase_since'] + min(300, used * 0.5 ** ((now-at)/900))
            promoted = min(eligible,key=rank)
            promoted.pop('used',None)  # the previous partial batch slice is not the new turn
            promoted.update(cls='factory', aged=True)

    def _rotate(self, holder, state):
        holder['ts'] = self.clock()
        holder.pop('used', None)
        if holder.pop('aged', False):
            holder['cls'] = 'batch'
            state['next_batch_turn'] = self.clock() + 300

    def _from_wall(self, state):
        """Times an older copy wrote with the wall clock (the old format, or a process of an older copy still running
        while this one is installed) become boot-relative, so both can share the state while the old ones finish."""
        offset = time.time() - self.clock()
        holder = state['holder']
        for entry in ([holder] + holder['nested'] if holder else []) + state['waiting']:
            for field in WALL_FIELDS:
                value = entry.get(field)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > WALL_SINCE:
                    entry[field] = value - offset

    def _gone(self, entry, held):
        if held and entry.get('ttl'):
            return self.clock() > entry['expires']
        if entry.get('pid') is not None:
            return not self.alive(entry['pid'], entry.get('pstart'))
        return self.clock() - entry['seen'] > entry['ttl']

    def _reap(self, state):
        holder = state['holder']
        if holder and self._gone(holder, held=True):
            state['holder'] = holder = None
        if holder:
            holder['nested'] = [n for n in holder['nested'] if not self._gone(n, held=True)]
        state['waiting'] = [w for w in state['waiting'] if not self._gone(w, held=False)]

    @staticmethod
    def _held(state, lid):
        """The holder or nested entry with this id, else None."""
        holder = state['holder']
        if not holder or not lid:
            return None
        if holder['id'] == lid:
            return holder
        return next((n for n in holder['nested'] if n['id'] == lid), None)

    def _entry(self, cls, name, kind, pid, ttl, parent):
        return dict(id=uuid.uuid4().hex[:12], name=name, cls=cls, kind=kind, pid=pid, ttl=ttl, parent=parent,
                    pstart=self.starts(pid) if pid is not None else None, ts=self.clock(), seen=self.clock(),
                    asked=self.clock(), nested=[])

    def request(self, name, cls='batch', kind='llm', pid=None, ttl=None, parent=None):
        if cls not in RANK:
            raise ValueError(f'unknown class {cls!r}; one of {", ".join(CLASSES)}')
        if pid is None and not ttl:
            raise ValueError('a request without a local process needs a ttl')
        entry = self._entry(cls, name, kind, pid, ttl, parent)
        with self._state() as state:
            # the cap holds wherever the parent is: holding, nested, or waiting after giving way
            up = self._held(state, parent) or next((w for w in state['waiting'] if w['id'] == parent), None)
            if up and RANK[cls] < RANK['batch' if up.get('aged') else up['cls']]:
                raise ValueError(f'a nested request cannot raise its class above {up["cls"]}')
            state['waiting'].append(entry)
        return entry['id']

    @staticmethod
    def _first(state):
        """The waiter whose turn it is: strictest class, then oldest; parked (idle) waiters do not want the GPU now."""
        return min((w for w in state['waiting'] if not w.get('idle')), key=by_turn, default=None)

    def _borrower(self, state):
        """The waiter a loan goes to: by turn among unparked waiters that asked within ASKED_WITHIN_S. A waiter of a
        lease version before 2026-12-14 never records asking, so it can neither borrow nor hold up the next one."""
        recent = self.clock() - ASKED_WITHIN_S
        return min((w for w in state['waiting'] if not w.get('idle') and w.get('asked', recent - 1) >= recent),
                   key=by_turn, default=None)

    def _lendable(self, holder, mine):
        return (self.lend_after and holder.get('idle') and not holder['nested'] and holder.get('kind') == 'llm'
                and mine.get('kind') == 'llm' and self.clock() - holder['idle'] >= self.lend_after)

    def _park(self, holder):
        # A TTL lease outlives the short-lived acquire process. Preserve its
        # remaining renewal window while parked, even across a strict handoff.
        if holder.get("ttl"):
            holder.update(pid=None, pstart=None, seen=holder["expires"] - holder["ttl"])
        else:
            holder["seen"] = self.clock()

    def try_grant(self, lid):
        """True when lid holds the GPU (or a nested lease) after this call. Raises HookFailed with the grant kept."""
        with self._state() as state:
            mine = next((w for w in state['waiting'] if w['id'] == lid), None)
            if mine is None:
                return self._held(state, lid) is not None
            mine['seen'] = mine['asked'] = self.clock()
            self._age_batch(state)
            if mine['ttl']:
                mine['expires'] = self.clock() + mine['ttl']
            if self._held(state, mine['parent']):
                state['holder']['nested'].append(mine)
            elif (state['holder'] and state['holder'].get('idle') and not state['holder']['nested']
                  and not (mine.get('aged') and (state['holder']['kind']=='media' or not self.lend_after))
                  and self._first(state) is mine and self._due(state['holder'], [mine])):
                # the holder works on the CPU (unit 28f): the GPU goes to this stricter (or slice-due) request now; the
                # holder keeps its place and its used slice, and waits for the turn at its next safe point
                holder = state['holder']
                if RANK[mine['cls']] < RANK[holder['cls']]:
                    holder['used'] = self.clock() - holder.get('granted', self.clock())
                else:
                    self._rotate(holder, state)
                # it stays parked (keeps its idle mark) until its next safe point asks again: granted back while it
                # still ran tests on the CPU, it held an unused GPU while others waited (2026-12-15: 6.6 min)
                holder.pop('loan', None)
                self._park(holder)
                state['waiting'].append(holder)
                state['holder'] = mine
                mine.pop('lent', None)
                mine['granted'] = self.clock() - mine.pop('used', 0)
            elif state['holder'] and self._borrower(state) is mine and self._lendable(state['holder'], mine):
                # a loan (unit 31): the idle holder keeps its place, its used slice and its idle mark (parked), so it
                # is not granted back until its next safe point clears the mark; then the borrower is due
                holder = state['holder']
                holder['used'] = self.clock() - holder.get('granted', self.clock())
                self._park(holder)
                holder['lent'] = True
                state['waiting'].append(holder)
                state['holder'] = mine
                mine['loan'] = holder['id']
                mine['granted'] = self.clock() - mine.pop('used', 0)
            elif state['holder'] is None and self._first(state) is mine:
                state['holder'] = mine
                mine.pop('lent', None)
                # a holder interrupted by a stricter request keeps the slice it had used (unit 28c review)
                mine['granted'] = self.clock() - mine.pop('used', 0)
            else:
                return False
            state['waiting'].remove(mine)
        if self.hook:
            try:
                self.hook(mine['kind'])
            except Exception as error:
                raise HookFailed(f'{mine["kind"]} hook failed: {error}') from error
        return True

    def hand_to(self, lid, pid):
        """The granted lease LID is held from now on while process PID lives (acquire --hold-pid)."""
        with self._state() as state:
            held = self._held(state, lid)
            start = self.starts(pid)
            if not held or start is None or not self.alive(pid, start):
                return False
            held.update(pid=pid, pstart=start, ttl=None)
            held.pop('expires', None)
            return True

    def idle(self, lid, on=True):
        """Mark LID as working on the CPU or as needing the GPU again. On the holder: a stricter waiter may take the
        GPU, and after lend_after a waiting LLM job may borrow it. On a waiter (a lender, or a job that gave way):
        parked, it is not granted until it asks again."""
        with self._state() as state:
            holder = state['holder']
            entry = holder if holder and holder['id'] == lid else next((w for w in state['waiting'] if w['id'] == lid), None)
            if entry is None:
                return False
            if on:
                entry['idle'] = entry.get('idle') or self.clock()  # an idle stretch counts from its start
            else:
                entry.pop('idle', None)
            return True

    def known(self, lid):
        with self._state() as state:
            return self._held(state, lid) is not None or any(w['id'] == lid for w in state['waiting'])

    def waiting(self, lid):
        with self._state() as state:
            return any(w['id'] == lid for w in state['waiting'])

    def release(self, lid):
        with self._state() as state:
            holder = state['holder']
            if holder and holder['id'] == lid:
                if holder.get('aged'):
                    state['next_batch_turn'] = self.clock() + 300
                state['holder'] = None
            elif holder:
                holder['nested'] = [n for n in holder['nested'] if n['id'] != lid]
            state['waiting'] = [w for w in state['waiting'] if w['id'] != lid]

    def renew(self, lid):
        with self._state() as state:
            held = self._held(state, lid)
            if held and held.get('ttl'):
                held['expires'] = self.clock() + held['ttl']
                return True
            for w in state['waiting']:
                if w['id'] == lid:
                    w['seen'] = self.clock()
                    return True
            return False

    def should_yield(self, lid):
        state = self.status()
        holder = state['holder']
        if not holder or holder['id'] != lid:
            return False
        return self._due(holder, state['waiting'])

    def _due(self, holder, waiting, *, drained=True):
        """A stricter request waits, or the lender of this borrowed GPU wants it back, or an equal one waits and the
        holder's time slice is used up. Parked (idle) waiters do not count."""
        waiting = [w for w in waiting if not w.get('idle')]
        return handoff_delay(holder, sorted(waiting, key=by_turn), self.clock(), self.slice_s, drained=drained) == 0

    def yield_turn(self, lid, waiter_pid=None, *, drained=True):
        """Give the GPU to a stricter waiter, keeping this lease's place in line; False when nobody stricter waits or
        nested leases still run. A ttl holder waits as waiter_pid (the process that waits for its turn), or on its
        ttl when none is given."""
        with self._state() as state:
            holder = state['holder']
            if drained:
                self._age_batch(state)
            if not holder or holder['id'] != lid or holder['nested'] or not self._due(holder, state['waiting'], drained=drained):
                return False
            holder.pop('loan', None)
            if any(RANK[w['cls']] < RANK[holder['cls']] and not w.get('idle') for w in state['waiting']):  # strict: keeps its place and slice
                holder['used'] = self.clock() - holder.get('granted', self.clock())
            else:  # a used-up slice: behind the equal waiters, with a fresh slice next time
                self._rotate(holder, state)
            if holder['ttl']:
                holder['pid'] = waiter_pid
                holder['pstart'] = self.starts(waiter_pid) if waiter_pid is not None else None
            holder['seen'] = self.clock()
            state['holder'] = None
            state['waiting'].append(holder)
            return True

    def wait(self, lid, poll, wait_max=None):
        """Until granted; LeaseLost when the request vanished or WAIT_MAX seconds passed (the request is withdrawn)."""
        until = None if wait_max is None else time.monotonic() + wait_max
        while not self.try_grant(lid):
            if not self.known(lid):
                raise LeaseLost(lid)
            if until is not None and time.monotonic() > until:
                self.release(lid)
                raise LeaseLost(f'{lid}: not granted within {wait_max:g} s')
            time.sleep(poll)

    def status(self):
        with self._state() as state:
            return {'holder': state['holder'], 'waiting': sorted(state['waiting'], key=by_turn)}


def shell_hook(command):
    if not command:
        return None
    return lambda kind: subprocess.run([*shlex.split(command), kind], check=True)


def say(text):
    print(f'{time.strftime("%T")} gpu-lease: {text}', file=sys.stderr)


def main(argv=None):
    p = argparse.ArgumentParser(prog='gpu-lease', description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('run', 'acquire'):
        s = sub.add_parser(name)
        s.add_argument('--name', required=True)
        s.add_argument('--class', dest='cls', default='batch', choices=CLASSES)
        s.add_argument('--kind', default='llm')
        s.add_argument('--wait-max', type=float, help='give up (exit 75) if not granted within this many seconds')
        if name == 'acquire':
            held = s.add_mutually_exclusive_group(required=True)
            held.add_argument('--ttl', type=float, help='held while the caller renews within this many seconds')
            held.add_argument('--hold-pid', type=int, help='held while this process lives (a long-running service on the '
                              'same host; no renewals, and every version of this tool checks it the same way)')
        else:
            s.add_argument('command', nargs=argparse.REMAINDER)
    for name in ('renew', 'release'):
        sub.add_parser(name).add_argument('id')
    sub.add_parser('checkpoint').add_argument('--no-wait', action='store_true', help='give way when due but return at once: '
                                              'for CPU-only work (tests, setup); the next safe point waits for the turn')
    r = sub.add_parser('rejoin', help='a job whose lease was reaped asks again, held while the calling process lives; prints the id')
    r.add_argument('--name', required=True)
    r.add_argument('--class', dest='cls', default='batch', choices=CLASSES)
    r.add_argument('--kind', default='llm')
    sub.add_parser('status')
    args = p.parse_args(argv)

    gpu = Gpu(os.environ.get('GPU_LEASE_DIR') or Path.home() / '.local/state/gpu-lease',
              hook=shell_hook(os.environ.get('GPU_LEASE_HOOK', '')))
    poll = float(os.environ.get('GPU_LEASE_POLL', '2'))
    parent = os.environ.get('GPU_LEASE_ID') or None

    if args.cmd == 'status':
        print(json.dumps(gpu.status(), indent=2))
        return 0
    if args.cmd == 'renew':
        return 0 if gpu.renew(args.id) else LOST
    if args.cmd == 'release':
        gpu.release(args.id)
        return 0
    if args.cmd == 'checkpoint':
        if parent and not gpu.known(parent):  # reaped already: say so (exit 75) instead of carrying on silently
            say('this lease is gone (reaped)')
            return LOST
        # if this process dies while waiting, the `run` that holds the lease takes its turn back for it
        # gives way when due, or waits too when another process of this job already gave the GPU away (safe points
        # before every model call, unit 28c, can run in several processes of one job)
        if parent and args.no_wait:  # CPU-only work ahead (unit 28f): while it lasts a stricter request may take the GPU;
            # the job keeps working, its `run` takes the turn back when it comes, and its next safe point waits until then
            gpu.idle(parent)
            return 0
        drained = os.environ.get('GFLO_DRAINED_CHECKPOINT') == '1'
        if parent:
            if not drained:
                current = gpu.status()['holder'] or {}
                drained = current.get('id') == parent and current.get('idle') is not None
            gpu.idle(parent, on=False)  # a model call follows: the GPU is in use again
        if parent and (gpu.yield_turn(parent, waiter_pid=os.getpid(), drained=drained) or gpu.waiting(parent)):
            say('giving way to another request')
            try:
                gpu.wait(parent, poll)
            except LeaseLost:
                return LOST
            except HookFailed as error:
                say(f'{error}; resuming anyway (the lease is held)')
            say('resumed')
        return 0
    if args.cmd == 'rejoin':
        # the caller (a job process whose `run` died) holds the new lease; its class is the one it was started with
        lid = gpu.request(args.name, args.cls, args.kind, pid=os.getppid())
        try:
            gpu.wait(lid, poll)
        except LeaseLost:
            return LOST
        except HookFailed as error:
            say(f'{error}; keeping the lease')
        print(lid)
        return 0
    if args.cmd == 'acquire':
        # waits as this process (dropped if it dies), then is held on the ttl alone: the caller renews or loses it
        lid = gpu.request(args.name, args.cls, args.kind, pid=os.getpid(), ttl=args.ttl, parent=parent)
        try:
            gpu.wait(lid, poll, args.wait_max)
            if args.hold_pid and not gpu.hand_to(lid, args.hold_pid):
                raise LeaseLost(f'{lid}: process {args.hold_pid} is not running')
        except LeaseLost:
            return LOST
        except HookFailed as error:
            say(str(error))
            gpu.release(lid)
            return 1
        except BaseException:
            gpu.release(lid)
            raise
        print(lid)
        return 0

    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        p.error('run needs a command after --')
    lid = gpu.request(args.name, args.cls, args.kind, pid=os.getpid(), parent=parent)
    child = None
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def forward(signum, _frame):
        if child and child.poll() is None:
            child.send_signal(signum)
        else:
            raise KeyboardInterrupt

    for sig in signals:
        signal.signal(sig, forward)
    try:
        gpu.wait(lid, poll, args.wait_max)
        signal.pthread_sigmask(signal.SIG_BLOCK, signals)  # no signal between starting the child and knowing it
        try:
            child = subprocess.Popen(command, env=dict(os.environ, GPU_LEASE_ID=lid, GPU_LEASE_NAME=args.name,
                                                                    GPU_LEASE_CLASS=args.cls, GPU_LEASE_KIND=args.kind),  # the child must not inherit the mask
                                     preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_UNBLOCK, signals))
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, signals)
        while True:
            try:
                rc = child.wait(timeout=poll)
                return 128 - rc if rc < 0 else rc
            except subprocess.TimeoutExpired:
                if gpu.waiting(lid):  # gave way at a checkpoint; take the turn back if the waiting checkpoint died
                    try:
                        gpu.try_grant(lid)
                    except HookFailed as error:
                        say(f'{error}; keeping the lease')
    except LeaseLost as error:
        say(f'no lease: {error}')
        return LOST
    except HookFailed as error:
        say(str(error))
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        gpu.release(lid)


if __name__ == '__main__':
    sys.exit(main())
