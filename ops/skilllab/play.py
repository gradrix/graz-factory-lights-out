#!/usr/bin/env python3
"""Builds gallery of the skills lab (https://play.ts.vpn.lmgx.site, mesh only): what the agent built in each run of
a build task (ops/skilllab/tasks/build), playable in the browser, beside its hidden-check score.

    play.py serve [--bind 100.64.0.5] [--port 18221]   gallery at /, a run's app at /<cell>/<trial>/, /health

Its own origin, separate from the lab view: the pages it serves are model-written code, so they must not share an
origin (cookies, storage, same-origin requests) with the lab's controls. GET only, files only from a trial's
artifacts/workspace/app directory (Harbor copies the task's declared artifact there), never outside it.
view.py serve starts it beside the lab view.
"""
import argparse
import html
import json
import mimetypes
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))
NAME = re.compile(r'^[\w.-]+$')
PREFIX = 'skilllab-build/'


def _rows(path):
    try:
        return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def app_dir(lab, cell, trial):
    """The served directory of one run, or None (names are checked; the path must stay inside the cell's jobs)."""
    if not (NAME.match(cell) and NAME.match(trial)) or cell in ('.', '..') or trial in ('.', '..'):
        return None
    jobs = (lab / 'runs' / cell / 'jobs').resolve()
    for found in jobs.glob(f'**/{trial}/artifacts/workspace/app'):
        found = found.resolve()
        if found.is_dir() and found.is_relative_to(jobs):
            return found
    return None


def builds(lab=None):
    """Every finished run of a build task: cell, arm, task, trial, score, check groups, cost, and whether an app
    directory was saved. Rows of running cells come from their finished tasks, as in the lab view."""
    lab = lab or LAB
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import view  # noqa: E402 - same row reading as the lab view
    out = []
    for c in view.cells(lab):
        for r in c['rows']:
            if not str(r.get('task', '')).startswith(PREFIX):
                continue
            out.append({'cell': c['cell'], 'arm': r.get('arm'), 'task': r['task'][len(PREFIX):], 'trial': r.get('trial'),
                        'score': r.get('score'), 'dims': r.get('dims') or {}, 'turns': r.get('turns'),
                        'tokens_in': r.get('tokens_in'), 'agent_s': r.get('agent_s'),
                        'app': bool(r.get('trial') and app_dir(lab, c['cell'], r['trial']))})
    return out


def e(value):
    return html.escape(str(value), quote=True)


def gallery(items):
    parts = ["""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Skills lab builds</title><style>
:root{--bg:#fbfbfa;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2de;--good:#1a7f4b;--bad:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe7;--muted:#9a9993;--line:#2c2c2a;--good:#4cc38a;--bad:#f97066}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 20px 60px} h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:28px 0 8px}
.muted{color:var(--muted)} table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top} th{font-weight:500;color:var(--muted);font-size:13px}
td.n{text-align:right} .good{color:var(--good)} .bad{color:var(--bad)} .dims{font-size:12px;color:var(--muted)} a{color:inherit}
</style></head><body><main><h1>Builds</h1>
<p class="muted">What the local model built in each run of a build task, with and without skills. Open a run to play it.
The score is the share of hidden checks passed (rules through the module's functions, then the page in a headless
browser). These pages are model-written code, served on their own address.</p>"""]
    if not items:
        parts.append('<p>No build runs yet.</p>')
    by_task = {}
    for b in items:
        by_task.setdefault(b['task'], []).append(b)
    for task in sorted(by_task):
        runs = sorted(by_task[task], key=lambda b: (b['arm'] != 'none', b['arm'] or '', -(b['score'] or 0)))
        parts.append(f'<h2>{e(task)}</h2><div style="overflow-x:auto" tabindex="0"><table><thead><tr><th>Skill</th><th>Run</th><th>Score</th><th>Checks</th>'
                     '<th>Turns</th><th>Seconds</th></tr></thead><tbody>')
        for b in runs:
            score = b['score']
            cls = 'good' if score is not None and score >= 0.99 else 'bad' if score is not None and score < 0.5 else ''
            link = (f'<a href="/{e(b["cell"])}/{e(b["trial"])}/">{e(b["trial"].rsplit("__", 1)[-1])}</a>' if b['app']
                    else f'<span class="muted">{e(b["trial"].rsplit("__", 1)[-1])} (no app saved)</span>')
            dims = ' · '.join(f'{e(k)} {v:.2f}' for k, v in b['dims'].items())
            parts.append(f'<tr><td>{e(b["arm"])}</td><td>{link}</td><td class="n {cls}">'
                         f'{"–" if score is None else f"{score:.2f}"}</td><td class="dims">{dims}</td>'
                         f'<td class="n">{e(b["turns"])}</td><td class="n">{e(b["agent_s"])}</td></tr>')
        parts.append('</tbody></table></div>')
    parts.append('</main></body></html>')
    return ''.join(parts)


def handler(lab):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, kind):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split('?')[0]
            if path == '/health':
                return self._send(200, b'ok\n', 'text/plain')
            if path == '/':
                return self._send(200, gallery(builds(lab)).encode(), 'text/html; charset=utf-8')
            if path == '/api.json':
                return self._send(200, json.dumps(builds(lab)).encode(), 'application/json')
            parts = path.strip('/').split('/')
            if len(parts) >= 2:
                root = app_dir(lab, parts[0], parts[1])
                if root and len(parts) == 2 and not path.endswith('/'):  # relative imports need the slash
                    self.send_response(301)
                    self.send_header('Location', path + '/')
                    self.end_headers()
                    return None
                if root:
                    rel = '/'.join(parts[2:]) or 'index.html'
                    if path.endswith('/') and parts[2:]:
                        rel += '/index.html'
                    target = (root / rel).resolve()
                    if target.is_relative_to(root) and target.is_file():
                        kind = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
                        if target.suffix in ('.js', '.mjs'):
                            kind = 'text/javascript'
                        return self._send(200, target.read_bytes(), kind)
            return self._send(404, b'not found\n', 'text/plain')

    return Handler


def serve(bind, port, lab=None):
    ThreadingHTTPServer((bind, port), handler(lab or LAB)).serve_forever()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('serve')
    s.add_argument('--bind', default='100.64.0.5')
    s.add_argument('--port', type=int, default=18221)
    sub.add_parser('json')
    a = p.parse_args(argv)
    if a.command == 'json':
        print(json.dumps(builds(), indent=1))
    else:
        serve(a.bind, a.port)


if __name__ == '__main__':
    main()
