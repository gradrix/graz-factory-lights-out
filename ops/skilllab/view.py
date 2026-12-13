#!/usr/bin/env python3
"""Skills lab view (unit 31): https://skills.ts.vpn.lmgx.site, read-only, mesh address only.

    view.py serve [--bind 100.64.0.5] [--port 18220]    page at /, data at /api.json, /health
    view.py json                                         the data once

Reads ~/skills-lab: every cell (runs/<cell>/cell.json, rows.jsonl, harbor.log) grouped into experiments by task list;
for each experiment the verdict of every arm against `none` (lab.compare), with the score interval drawn against the
no-skill arm's noise floor and the cost measures beside it; the GPU lease; promotions (promotions.jsonl). Rows hold no
task text or model output, so nothing private is shown beyond task names of a public suite.
"""
import argparse
import html
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))
LEASE = Path(os.environ.get('GPU_LEASE_DIR', Path.home() / '.local' / 'state' / 'gpu-lease'))
COST = (('turns', 'turns'), ('tool_calls', 'tool calls'), ('tokens_in', 'tokens in'), ('tokens_out', 'tokens out'),
        ('agent_s', 'seconds'))


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def read_rows(path):
    try:
        return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def cells(lab_dir=None):
    lab_dir = lab_dir or LAB
    out = []
    for cell_json in sorted((lab_dir / 'runs').glob('*/cell.json')):
        d = cell_json.parent
        meta = read_json(cell_json, {})
        rows = read_rows(d / 'rows.jsonl')
        log = (d / 'harbor.log').read_text(errors='replace') if (d / 'harbor.log').exists() else ''
        done = 'cell ' in log and ' rows' in log.splitlines()[-1] if log.strip() else False
        trials = len(list((d / 'jobs').glob('*/*/result.json')))
        out.append({'cell': d.name, 'arm': meta.get('arm'), 'tasks_file': meta.get('tasks'), 'k': meta.get('k'),
                    'model': meta.get('model'), 'code': meta.get('code'), 'started': meta.get('started'),
                    'done': done, 'trials_done': trials, 'rows': rows})
    return out


def experiments(all_cells):
    by_list = {}
    for c in all_cells:
        by_list.setdefault((c['tasks_file'], c['model']), []).append(c)
    out = []
    for (tasks_file, model), group in by_list.items():
        rows = [r for c in group for r in c['rows']]
        arms = sorted({c['arm'] for c in group if c['arm'] != 'none'})
        name = Path(tasks_file or '?').stem
        out.append({'name': name, 'model': model, 'cells': [c['cell'] for c in group],
                    'tasks': len({r['task'] for r in rows}), 'trials': len(rows),
                    'base': next(({'trials': len(c['rows'])} for c in group if c['arm'] == 'none'), None),
                    'noise': lab.noise_floor(rows, 'none'),
                    'arms': [lab.compare(rows, arm) for arm in arms]})
    return out


def lease():
    state = read_json(LEASE / 'state.json', {}) or {}
    holder = state.get('holder') or {}
    return {'holder': holder.get('name'), 'cls': holder.get('cls'), 'idle': bool(holder.get('idle')),
            'loan': bool(holder.get('loan')),
            'waiting': [{'name': w.get('name'), 'cls': w.get('cls'), 'parked': bool(w.get('idle'))}
                        for w in state.get('waiting') or []]}


def data():
    all_cells = cells()
    return {'at': time.strftime('%Y-%m-%d %H:%M'), 'lease': lease(), 'experiments': experiments(all_cells),
            'cells': [{k: v for k, v in c.items() if k != 'rows'} | {'rows': len(c['rows'])} for c in all_cells],
            'promotions': read_rows(LAB / 'promotions.jsonl')}


def e(value):
    return html.escape(str(value))


def _num(value, digits=3):
    if value is None:
        return '–'
    if isinstance(value, float):
        return f'{value:+.{digits}f}' if digits else f'{value:+.0f}'
    return str(value)


def interval_bar(m, noise):
    """The score difference's 90% interval on a fixed -0.5..+0.5 axis, the noise band shaded around zero."""
    if not m:
        return '<span class="muted">no paired data</span>'
    span = AXIS

    def x(v):
        return 100 + max(-span, min(span, v)) / span * 100

    band = noise['halfwidth'] if noise else 0
    return (f'<svg class="bar" viewBox="0 0 200 14" role="img" '
            f'aria-label="difference {m["diff"]:+.3f}, 90% interval {m["low90"]:+.3f} to {m["high90"]:+.3f}">'
            f'<rect x="{x(-band):.1f}" y="0" width="{x(band) - x(-band):.1f}" height="14" class="noise"/>'
            f'<line x1="100" y1="0" x2="100" y2="14" class="zero"/>'
            f'<line x1="{x(m["low90"]):.1f}" y1="7" x2="{x(m["high90"]):.1f}" y2="7" class="ci"/>'
            f'<circle cx="{x(m["diff"]):.1f}" cy="7" r="3.5" class="pt"/></svg>')


AXIS = 0.3  # the score-difference axis of the bars: -0.3 .. +0.3

VERDICT_CLASS = {'helps': 'good', 'hurts': 'bad', 'no evidence': 'flat'}


def page(d):
    lease_ = d['lease']
    holder = (f'{e(lease_["holder"])} <span class="muted">({e(lease_["cls"])}{", idle" if lease_["idle"] else ""}'
              f'{", borrowed" if lease_["loan"] else ""})</span>') if lease_['holder'] else 'free'
    waiting = ', '.join(f'{e(w["name"])}{" (parked)" if w["parked"] else ""}' for w in lease_['waiting']) or 'nobody'
    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Skills lab</title><style>
:root{{--bg:#fbfbfa;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2de;--good:#1a7f4b;--bad:#b42318;--flat:#6b6b66;--ci:#2f5fb3;--noise:#ecebe7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161615;--fg:#ecebe7;--muted:#9a9993;--line:#2c2c2a;--good:#4cc38a;--bad:#f97066;--flat:#9a9993;--ci:#84adff;--noise:#262625}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1080px;margin:0 auto;padding:28px 20px 60px}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:32px 0 8px}} h3{{font-size:15px;margin:20px 0 6px}}
p{{margin:4px 0 10px}} .muted{{color:var(--muted)}}
table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:middle}}
th{{font-weight:600;font-size:13px;color:var(--muted)}} td.n{{text-align:right}}
.good{{color:var(--good);font-weight:600}} .bad{{color:var(--bad);font-weight:600}} .flat{{color:var(--flat)}}
svg.bar{{width:200px;height:14px;display:block}} .scale{{display:flex;justify-content:space-between;width:200px;font-size:11px;font-weight:400}}
.wrap{{overflow-x:auto}} .noise{{fill:var(--noise)}} .zero{{stroke:var(--muted);stroke-width:.6}}
.ci{{stroke:var(--ci);stroke-width:2.5}} .pt{{fill:var(--ci)}}
.status{{display:flex;gap:28px;flex-wrap:wrap;padding:12px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}}
.status div span{{display:block;font-size:12px;color:var(--muted)}}
@media (max-width:720px){{.hide-s{{display:none}}}}
</style></head><body><main>
<h1>Skills lab</h1>
<p class="muted">Does a skill make the local model better at real tasks? Each arm runs the same tasks several times as the
no-skill arm; a skill counts as helping only when its paired gain clears zero and the no-skill arm's own noise. Updated {e(d['at'])}.</p>
<div class="status"><div><span>GPU</span>{holder}</div><div><span>Waiting</span>{waiting}</div>
<div><span>Cells</span>{sum(c['done'] for c in d['cells'])} done, {sum(not c['done'] for c in d['cells'])} running or queued</div></div>"""]
    for x in d['experiments']:
        noise = x['noise']
        noise_text = (f'no-skill noise ±{noise["halfwidth"]:.3f} ({noise["tasks_that_vary"]:.0%} of tasks vary between runs)'
                      if noise else 'no-skill noise not measured yet (needs ≥2 runs per task)')
        parts.append(f'<h2>{e(x["name"])}</h2><p class="muted">{e(x["model"])} · {x["tasks"]} tasks · {x["trials"]} runs · {noise_text}</p>')
        if not x['arms']:
            parts.append('<p class="muted">Only the no-skill arm so far.</p>')
            continue
        parts.append('<div class="wrap"><table><thead><tr><th>Arm</th><th>Verdict</th><th>Score: skill − none, 90% interval; grey = noise'
                     f'<div class="scale"><span>−{AXIS}</span><span>0</span><span>+{AXIS}</span></div></th><th class="n">Δ score</th>'
                     '<th class="n">Opened</th>' + ''.join(f'<th class="n hide-s">Δ {e(label)}</th>' for _, label in COST) +
                     '</tr></thead><tbody>')
        for a in x['arms']:
            m = a['metrics']
            score = m.get('score')
            cost = ''.join(f'<td class="n hide-s">{_num((m.get(key) or {}).get("diff"), 0 if key != "turns" else 1)}</td>'
                           for key, _ in COST)
            opened = '–' if a.get('skill_opened_share') is None else f'{a["skill_opened_share"]:.0%}'
            parts.append(f'<tr><td>{e(a["arm"])}</td><td class="{VERDICT_CLASS.get(a["verdict"], "flat")}">{e(a["verdict"])}</td>'
                         f'<td>{interval_bar(score, noise)}</td><td class="n">{_num((score or {}).get("diff"))}</td>'
                         f'<td class="n">{opened}</td>{cost}</tr>')
        parts.append('</tbody></table></div>')
    parts.append('<h2>Published skills</h2>')
    if d['promotions']:
        parts.append('<table><thead><tr><th>Skill</th><th>When</th><th>Held-out gain</th></tr></thead><tbody>' + ''.join(
            f'<tr><td><a href="https://github.com/gradrix/skills/tree/main/skills/{e(p["skill"])}">{e(p["skill"])}</a></td>'
            f'<td>{e(p.get("at", ""))}</td><td>{e(p.get("note", ""))}</td></tr>' for p in d['promotions']) + '</tbody></table>')
    else:
        parts.append('<p class="muted">None yet. A skill is published to github.com/gradrix/skills only after it helps on the search '
                     'tasks and again on held-out tasks, the model actually opened it, the AI judge does not rate it worse, and it '
                     'contains nothing private.</p>')
    parts.append('<h2>Cells</h2><div class="wrap"><table><thead><tr><th>Cell</th><th>Arm</th><th class="n">Runs</th><th>State</th>'
                 '<th class="hide-s">Started</th></tr></thead><tbody>')
    for c in reversed(d['cells']):
        state = 'done' if c['done'] else f'{c["trials_done"]} finished'
        parts.append(f'<tr><td>{e(c["cell"])}</td><td>{e(c["arm"])}</td><td class="n">{c["rows"]}</td><td>{e(state)}</td>'
                     f'<td class="hide-s muted">{e((c["started"] or "")[:16].replace("T", " "))}</td></tr>')
    parts.append('</tbody></table></div></main></body></html>')
    return ''.join(parts)


def serve(bind, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split('?')[0]
            if path == '/health':
                body, kind = b'ok\n', 'text/plain'
            elif path == '/api.json':
                body, kind = json.dumps(data(), indent=1).encode(), 'application/json'
            elif path == '/':
                body, kind = page(data()).encode(), 'text/html; charset=utf-8'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    ThreadingHTTPServer((bind, port), Handler).serve_forever()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('serve')
    s.add_argument('--bind', default='100.64.0.5')
    s.add_argument('--port', type=int, default=18220)
    sub.add_parser('json')
    a = p.parse_args(argv)
    if a.command == 'json':
        print(json.dumps(data(), indent=1))
    else:
        serve(a.bind, a.port)


if __name__ == '__main__':
    main()
