"""Pi conversations of skills lab trials on the skills site (mesh only): /live lists the trials running now and the
latest finished ones, /trial/<cell>/<trial> shows one conversation, newest first: the task prompt, the model's thinking,
its replies and tool calls, and the tool output.

Source: each trial's agent/pi.txt, Pi's JSON event stream, written while the run goes (runs/<cell>/jobs/<task>/<date>/
<trial>/agent/pi.txt). Cells whose names start with _ are archives and calibration runs: listed under their own names
too, since their transcripts are as useful. The lab's keys (the relay client key the trial container gets, the router
key) are replaced by [key] wherever a run printed them; so is any long Bearer token.
"""
import html
import json
import re
import time
from pathlib import Path

NAME = re.compile(r'[\w.+~-]{1,160}')
LIVE_S = 600          # a trial whose log changed in the last 10 minutes counts as running
MAX_TEXT = 6000       # longer tool output and replies are cut in the middle
RECENT = 25


def keys(lab):
    found = []
    for f in (Path(lab) / 'state' / 'client-key', Path.home() / '.local' / 'state' / 'gflo-router' / 'api-key'):
        try:
            value = f.read_text().strip()
        except OSError:
            continue
        if len(value) >= 8:
            found.append(value)
    return found


def redact(text, secret):
    for value in secret:
        text = text.replace(value, '[key]')
    return re.sub(r'(?i)(bearer\s+)[\w.~+/-]{16,}', r'\1[key]', text)


def trials(lab):
    """Every trial with a Pi log, newest change first: cell, task, trial, the log's age in seconds."""
    now = time.time()
    found = []
    for log in Path(lab).glob('runs/*/jobs/*/*/*/agent/pi.txt'):
        trial = log.parent.parent
        try:
            age = now - log.stat().st_mtime
        except OSError:
            continue
        found.append(dict(cell=trial.parents[3].name, task=trial.parents[1].name, trial=trial.name, age=age))
    return sorted(found, key=lambda t: t['age'])


def find(lab, cell, trial):
    if not (NAME.fullmatch(cell) and NAME.fullmatch(trial)) or '..' in (cell, trial):
        return None
    return next((Path(lab) / 'runs' / cell / 'jobs').glob(f'*/*/{trial}/agent/pi.txt'), None)


def _cut(text):
    if len(text) <= MAX_TEXT:
        return text
    half = MAX_TEXT // 2
    return f'{text[:half]}\n\n[… {len(text) - MAX_TEXT:,} characters left out …]\n\n{text[-half:]}'


def messages(log, secret=()):
    """The conversation: [{role, at, blocks: [{kind, text, name}]}] in order, and whether a reply is being written."""
    out, writing = [], False
    try:
        lines = Path(log).read_text(errors='replace').splitlines()
    except OSError:
        return out, writing
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the line being written
        message = event.get('message') if isinstance(event, dict) else None
        if not isinstance(message, dict):
            continue
        role, kind = message.get('role'), event.get('type')
        if role == 'assistant' and kind == 'message_start':
            writing = True
        if not ((kind == 'message_end' and role in ('assistant', 'toolResult'))
                or (kind == 'message_start' and role == 'user')):
            continue
        if role == 'assistant':
            writing = False
        content = message.get('content')
        if isinstance(content, str):
            content = [{'type': 'text', 'text': content}]
        blocks = []
        for b in content or []:
            if not isinstance(b, dict):
                continue
            t = b.get('type')
            if t == 'thinking':
                blocks.append(dict(kind='thinking', text=b.get('thinking', '')))
            elif t == 'text':
                blocks.append(dict(kind='result' if role == 'toolResult' else 'text', text=b.get('text', ''),
                                   name=message.get('toolName')))
            elif t == 'toolCall':
                args = b.get('arguments')
                if isinstance(args, dict) and set(args) == {'command'}:
                    args = args['command']
                elif not isinstance(args, str):
                    args = json.dumps(args, indent=1, ensure_ascii=False)
                blocks.append(dict(kind='call', name=b.get('name', '?'), text=args))
        for b in blocks:
            b['text'] = _cut(redact(str(b['text']), secret))
        stop = message.get('stopReason')
        out.append(dict(role=role, at=message.get('timestamp'), blocks=blocks,
                        error=bool(message.get('isError')), stop=stop if stop not in (None, 'stop', 'toolUse') else None))
    return out, writing


def _age(seconds):
    seconds = int(seconds)
    if seconds < 90:
        return f'{seconds} s ago'
    if seconds < 5400:
        return f'{seconds // 60} min ago'
    if seconds < 172800:
        return f'{seconds // 3600} h ago'
    return f'{seconds // 86400} days ago'


STYLE = """
.msg{border-left:3px solid var(--line);padding:.2rem .8rem;margin:.8rem 0}
.msg.assistant{border-color:#3b6fd4}.msg.toolResult{border-color:var(--line)}.msg.user{border-color:var(--good)}
.msg.err{border-color:var(--bad)}
pre{white-space:pre-wrap;word-break:break-word;font-size:.82rem;margin:.3rem 0;max-height:32rem;overflow:auto}
.call pre{background:rgba(127,127,127,.12);padding:.4rem;border-radius:4px}
.who{font-size:.8rem;color:var(--muted)}
"""


def _e(value):
    return html.escape(str(value))


def live_page(lab, css):
    rows = trials(lab)
    running = [t for t in rows if t['age'] < LIVE_S]
    done = [t for t in rows if t['age'] >= LIVE_S][:RECENT]

    def table(items):
        if not items:
            return '<p class="muted">None.</p>'
        body = ''.join(
            f'<tr><td><a href="/trial/{_e(t["cell"])}/{_e(t["trial"])}">{_e(t["task"].removeprefix("task_"))}</a></td>'
            f'<td>{_e(t["cell"])}</td><td>{_e(_age(t["age"]))}</td></tr>' for t in items)
        return f'<table><tr><th>Task</th><th>Cell</th><th>Last change</th></tr>{body}</table>'
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="20">'
            f'<title>Live trials · Skills lab</title><style>{css}{STYLE}</style></head><body><main>'
            f'<p style="float:right;margin:0"><a href="/">Skills lab →</a></p><h1>Live trials</h1>'
            f'<p class="muted">Pi\'s conversation in each trial: the task, the model\'s thinking and replies, its tool '
            f'calls and their output. Refreshes every 20 s.</p>'
            f'<h2>Running now</h2>{table(running)}<h2>Latest finished</h2>{table(done)}</main></body></html>')


def trial_page(lab, cell, trial, css):
    log = find(lab, cell, trial)
    if log is None:
        return None
    convo, writing = messages(log, keys(lab))
    age = time.time() - log.stat().st_mtime
    live = age < LIVE_S
    task = log.parents[3].name.removeprefix('task_')
    parts = []
    for m in reversed(convo):
        who = {'assistant': 'model', 'toolResult': 'tool output', 'user': 'task'}[m['role']]
        if m['stop']:
            who += f' · stopped: {m["stop"]}'
        inner = []
        for b in m['blocks']:
            text = _e(b['text'])
            if b['kind'] == 'thinking':
                inner.append(f'<details><summary class="who">thinking ({len(b["text"]):,} characters)</summary><pre>{text}</pre></details>')
            elif b['kind'] == 'call':
                inner.append(f'<div class="call"><span class="who">{_e(b["name"])}</span><pre>{text}</pre></div>')
            elif b['kind'] == 'result' and len(b['text']) > 1500:
                inner.append(f'<details><summary class="who">{len(b["text"]):,} characters</summary><pre>{text}</pre></details>')
            else:
                inner.append(f'<pre>{text}</pre>')
        if m['role'] == 'user':
            inner = [f'<details><summary class="who">task prompt</summary>{"".join(inner)}</details>']
        parts.append(f'<div class="msg {m["role"]}{" err" if m["error"] else ""}"><div class="who">{_e(who)}</div>{"".join(inner)}</div>')
    state = ('writing a reply…' if writing else 'running') if live else f'finished, last change {_age(age)}'
    calls = sum(b['kind'] == 'call' for m in convo for b in m['blocks'])
    refresh = '<meta http-equiv="refresh" content="15">' if live else ''
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1">{refresh}<title>{_e(task)} · Skills lab</title>'
            f'<style>{css}{STYLE}</style></head><body><main>'
            f'<p style="float:right;margin:0"><a href="/live">Live trials →</a></p><h1>{_e(task)}</h1>'
            f'<p class="muted">{_e(cell)} · {_e(trial)} · {_e(state)} · '
            f'{sum(m["role"] == "assistant" for m in convo)} replies, {calls} tool calls. Newest first'
            f'{"; refreshes every 15 s" if live else ""}.</p>{"".join(parts) or "<p>No messages yet.</p>"}</main></body></html>')
