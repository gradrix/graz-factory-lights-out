#!/usr/bin/env python3
"""Skills lab view (unit 31): https://skills.ts.vpn.lmgx.site, read-only, mesh address only.

    view.py serve [--bind 100.64.0.5] [--port 18220]    page at /, data at /api.json, /health
    view.py json                                         the data once

Reads ~/skills-lab: every cell (runs/<cell>/cell.json, rows.jsonl, harbor.log) grouped into experiments by task list;
for each experiment the verdict of every arm against `none` (lab.compare), with the score interval drawn against the
no-skill arm's noise floor and the cost measures beside it; the GPU lease; promotions (promotions.jsonl). Rows hold no
task text or model output, so nothing private is shown beyond task names of a public suite.
/live and /trial/<cell>/<trial> (transcript.py) show Pi's conversations in trials, keys redacted.
"""
import argparse
import html
import json
import os
import re
import sys
import time
from urllib.parse import unquote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402
import projection
from compare_pool import comparisons

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))
LEASE = Path(os.environ.get('GPU_LEASE_DIR', Path.home() / '.local' / 'state' / 'gpu-lease'))
PLAY_URL = os.environ.get('SKILLS_PLAY_URL', 'https://play.ts.vpn.lmgx.site/')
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


_LIVE = {}


def live_rows(d, arm):
    """Rows of a running cell's finished tasks (OUT/done/<task>), so results show while the cell runs; the cell
    writes rows.jsonl only at its end. Cached until another task finishes."""
    done = sorted(p.name for p in (d / 'done').glob('*')) if (d / 'done').is_dir() else []
    key = (str(d), tuple(done))
    if _LIVE.get(str(d), (None,))[0] != key:
        calls = read_rows(d / 'calls.jsonl')
        rows = []
        for task in done:
            for job in lab.job_dirs(d / 'jobs' / task):
                try:
                    rows += lab.rows(job, arm, calls)
                except (OSError, ValueError, KeyError):
                    continue
        _LIVE[str(d)] = (key, rows)
    return _LIVE[str(d)][1]


def eta(started, tasks_done, tasks_total):
    """Expected finish from the cell's own pace so far (None before its first task or when done)."""
    try:
        start = time.mktime(time.strptime(started[:19], '%Y-%m-%dT%H:%M:%S'))
    except (TypeError, ValueError):
        return None
    if not tasks_done or not tasks_total or tasks_done >= tasks_total:
        return None
    return time.strftime('%a %H:%M', time.localtime(time.time() + (time.time() - start) / tasks_done * (tasks_total - tasks_done)))


def cells(lab_dir=None):
    lab_dir = lab_dir or LAB
    out = []
    for cell_json in sorted((lab_dir / 'runs').glob('*/cell.json')):
        d = cell_json.parent
        meta = read_json(cell_json, {})
        rows = read_rows(d / 'rows.jsonl')
        log = (d / 'harbor.log').read_text(errors='replace') if (d / 'harbor.log').exists() else ''
        last = log.rstrip().splitlines()[-1] if log.strip() else ''
        done = last.startswith('cell ') and ' exit 0, ' in last
        live = False
        if not done and not rows:
            rows, live = live_rows(d, meta.get('arm')), True
        trials = sum(1 for p in (d / 'jobs').rglob('result.json') if (p.parent / 'trial.log').exists())
        tasks_total = len(Path(meta['tasks']).read_text().split()) if meta.get('tasks') and Path(meta['tasks']).exists() else None
        tasks_done = len(list((d / 'done').glob('*'))) if (d / 'done').is_dir() else None
        out.append({'cell': d.name, 'arm': meta.get('arm'), 'tasks_file': meta.get('tasks'), 'k': meta.get('k'),
                    'model': meta.get('model'), 'code': meta.get('code'), 'started': meta.get('started'),
                    'done': done, 'trials_done': trials, 'rows': rows, 'live': live,
                    'tasks_done': tasks_done, 'tasks_total': tasks_total,
                    'eta': None if done else eta(meta.get('started'), tasks_done, tasks_total)})
        out[-1]['health'] = health(rows, d)
    return out


def experiments(all_cells):
    by_list = {}
    for c in all_cells:
        if '-screen-' in c['cell']:
            continue  # exploration screens are compared with their skill, shown under the exploration
        by_list.setdefault((c['tasks_file'], c['model']), []).append(c)
    out = []
    for (tasks_file, model), group in by_list.items():
        rows = [r for c in group for r in c['rows']]
        arms = sorted({c['arm'] for c in group if c['arm'] != 'none'})
        name = Path(tasks_file or '?').stem
        baseline = any(c['arm'] == 'none' for c in group)
        results = comparisons(lab, rows, arms + (['none'] if baseline else []))
        out.append({'name': name, 'model': model, 'cells': [c['cell'] for c in group],
                    'tasks': len({r['task'] for r in rows}), 'trials': len(rows),
                    'base': next(({'trials': len(c['rows'])} for c in group if c['arm'] == 'none'), None),
                    'noise': lab.noise_floor(rows, 'none'), 'live': any(c.get('live') for c in group),
                    'headroom': results[-1].get('headroom') if baseline else None,
                    'arms': results[:len(arms)]})
    return out


def explorations(lab_dir=None):
    out = []
    for path in sorted(((lab_dir or LAB) / 'experiments').glob('*.json')):
        x = read_json(path, {}) or {}
        if x.get('kind') == 'explore':
            out.append(x)
    return out


def lease():
    state = read_json(LEASE / 'state.json', {}) or {}
    holder = state.get('holder') or {}
    return {'holder': holder.get('name'), 'cls': holder.get('cls'), 'idle': bool(holder.get('idle')),
            'loan': bool(holder.get('loan')),
            'waiting': [{'name': w.get('name'), 'cls': w.get('cls'), 'parked': bool(w.get('idle'))}
                        for w in state.get('waiting') or []]}


def health(rows, d):
    """How a cell's runs went: scored, without a model answer, timed out, without a reward, other errors, and task
    attempts thrown away because no run got a model answer (cell.sh reruns them). `bad`: over 10% not scored."""
    void = sum(1 for r in rows if r.get('exception') == 'no model answer')
    timeout = sum(1 for r in rows if 'Timeout' in str(r.get('exception') or ''))
    unscored = sum(1 for r in rows if r.get('score') is None)
    no_reward = sum(1 for r in rows if r.get('score') is None and not r.get('exception'))
    gpu_wait = sum(1 for r in rows if r.get('exception') == 'timed out waiting for the GPU')
    other = unscored - void - gpu_wait - no_reward - sum(1 for r in rows if r.get('score') is None and 'Timeout' in str(r.get('exception') or ''))
    reruns = sum(len(p.read_text().splitlines()) for p in (Path(d) / 'void').glob('*')) if (Path(d) / 'void').is_dir() else 0
    return {'runs': len(rows), 'scored': len(rows) - unscored, 'void': void, 'timeout': timeout, 'gpu_wait': gpu_wait, 'no_reward': no_reward,
            'other': max(other, 0), 'void_attempts': reruns, 'bad': bool(rows) and unscored / len(rows) > 0.1}


def revision_panel(report):
    if not report:
        return ''
    heading = '<h2>Revision evidence</h2>'
    if report['status'] != 'exploratory':
        return heading + f'<p>Report {e(report["status"])}. Estimates unavailable.</p>'
    parts = [heading, f'<p>{e(report["old"][:10])} → {e(report["new"][:10])} · '
             'Exploratory screen · Holdout unverified · Inconclusive</p>',
             f'<p>{report["planned"]} planned · {report["finished"]} finished · '
             f'{report["valid"]} valid · {report["excluded"]} excluded · {report["missing"]} missing</p>',
             f'<p>{report["matched"]} matched pairs · {report["tasks"]} tasks · '
             f'{report["families"]} independent families</p>']
    for key, label in [('quality', 'Graded reward change'), ('pass_delta', 'Verified pass change'),
                       ('saving', 'Token saving per verified success')]:
        interval = report[key]
        units = '%' if key == 'saving' else ' pp'
        value = 'unavailable'
        if interval:
            point, low, high = (f'{x*100:+.2f}{units}' for x in interval)
            value = f'{point} (95% interval {low} to {high})'
        parts.append(f'<p>{label} · {value}</p>')
    costs = ['unavailable' if v is None else f'{v:,.1f}' for v in report['tokens_per_success']]
    parts.append(f'<p>Tokens per verified success · {costs[0]} → {costs[1]}</p>')
    return ''.join(parts)


def data():
    all_cells = cells()
    replays = [report | {"name": path.parents[1].name, "run": path.parent.name} for path in sorted((LAB / "replays").glob("*/*/comparison.json"))
               if (report := read_json(path, None))]
    return {"validity": projection.load(LAB), "replays": replays, 'at': time.strftime('%Y-%m-%d %H:%M'), 'lease': lease(), 'experiments': experiments(all_cells),
            'cells': [{k: v for k, v in c.items() if k != 'rows'} | {'rows': len(c['rows'])} for c in all_cells],
            'promotions': read_rows(LAB / 'promotions.jsonl'), 'explorations': explorations(),
            'skills': __import__('skillpage').arms_index(all_cells),
            'upstream': read_json(LAB / 'upstream' / 'state.json', None),
            'alert': (LAB / 'state' / 'health-alert').read_text().strip() if (LAB / 'state' / 'health-alert').exists() else None}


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


def _unit_key(unit):
    return [int(n) for n in unit[1:].split('.')] + ([0] if unit.startswith('i') else [])


def unit_reading(u):
    """What the screen says about one part of the text; the effect is the score with the part minus without it."""
    if u.get('diff') is None:
        return 'flat', 'no data'
    beyond = u.get('noise') is not None and abs(u['diff']) > u['noise']
    if u.get('p_above_0', 0.5) >= 0.8 and beyond:
        return 'bad', 'better without it'
    if u.get('p_above_0', 0.5) <= 0.2 and beyond:
        return 'good', 'carries weight'
    return 'flat', 'no clear effect'


STAGE_TEXT = {'deps': 'waiting for the base runs of the skill and of no skill', 'items': 'removing one item at a time',
              'sentences': 'removing one sentence at a time', 'prune': 'trying the text without the parts it is better without',
              'confirm': 'confirming the best text on all search tasks, then held-out', 'done': 'finished'}


def exploration(x):
    stage = x.get('stage', '')
    stage_text = STAGE_TEXT.get(stage) or (f'rewrites by the model, round {stage[len("rewrite"):]}' if stage.startswith('rewrite') else stage)
    res = x.get('results') or {}
    units = res.get('units') or {}
    pending = {a.split('~-', 1)[1] for a in x.get('pending', []) if '~-' in a}
    noise = next((u.get('noise') for u in units.values() if u.get('noise') is not None), None)
    out = [f'<h2>Exploring {e(x.get("skill"))}</h2><p class="muted">Now: {e(stage_text)} · {len(x.get("screen") or [])} screening '
           f'tasks × {x.get("k")} runs per variant · base runs from {e(x.get("base"))}'
           + (f' · skill noise ±{noise:.3f}' if noise is not None else '') + '</p>']
    shown = sorted(set(units) | pending, key=_unit_key)
    if shown:
        out.append('<div class="wrap"><table><thead><tr><th>Part</th><th>Text</th><th>What it does</th>'
                   '<th>Score with it − without, 90% interval'
                   f'<div class="scale"><span>−{AXIS}</span><span>0</span><span>+{AXIS}</span></div></th>'
                   '<th class="n">Δ score</th><th class="n hide-s">Δ turns</th><th class="n hide-s">Δ tokens in</th></tr></thead><tbody>')
        for unit in shown:
            text = (x.get('units') or {}).get(unit, '').replace('**', '')
            short = text if len(text) <= 110 else text[:107] + '…'
            u = units.get(unit)
            indent = ' class="sub"' if unit.startswith('s') else ''
            if not u:
                out.append(f'<tr><td{indent}>{e(unit)}</td><td title="{e(text)}">{e(short)}</td><td class="muted">queued</td>'
                           '<td></td><td></td><td class="hide-s"></td><td class="hide-s"></td></tr>')
                continue
            cls, reading = unit_reading(u)
            # the variant ran without the part: the part's effect is the negated difference
            m = None if u.get('diff') is None else {'diff': -u['diff'], 'low90': -u['high90'], 'high90': -u['low90']}
            share = u.get('cost_share') or {}
            pct = lambda v: '–' if v is None else f'{-v:+.0%}'
            out.append(f'<tr><td{indent}>{e(unit)}</td><td title="{e(text)}">{e(short)}</td><td class="{cls} nw">{e(reading)}</td>'
                       f'<td>{interval_bar(m, {"halfwidth": u.get("noise") or 0})}</td><td class="n">{_num(m and m["diff"])}</td>'
                       f'<td class="n hide-s">{pct(share.get("turns"))}</td><td class="n hide-s">{pct(share.get("tokens_in"))}</td></tr>')
        out.append('</tbody></table></div>')
    if res.get('pruned'):
        p = res['pruned']
        out.append(f'<p>Without {e(", ".join(p.get("removed", [])))}: {_num(p.get("diff"))} against the full text '
                   f'(p above 0 {p.get("p_above_0")}).</p>')
    rewrites = res.get('rewrites') or []
    if rewrites:
        out.append('<div class="wrap"><table><thead><tr><th>Rewrite</th><th>Round</th><th class="n">Δ vs its parent</th>'
                   '<th class="n">Δ vs original</th><th class="n hide-s">Δ vs no skill</th><th>Outcome</th></tr></thead><tbody>')
        for w in rewrites:
            if 'arm' not in w:
                out.append(f'<tr><td class="muted" colspan="6">round {w.get("generation")}: {e(w.get("note", ""))}</td></tr>')
                continue
            won = w['arm'] == x.get('parent') or any(w['arm'] == v.get('parent') for v in rewrites if 'parent' in v)
            out.append(f'<tr><td>{e(w["arm"].split("~")[-1])}</td><td>{w.get("generation")}</td><td class="n">{_num(w.get("diff"))}</td>'
                       f'<td class="n">{_num(w.get("vs_original"))}</td><td class="n hide-s">{_num(w.get("vs_none"))}</td>'
                       f'<td class="{"good" if won else "flat"}">{"kept" if won else "dropped"}</td></tr>')
        out.append('</tbody></table></div>')
    best = x.get('parent')
    if best and best != x.get('skill') and (x.get('variants') or {}).get(best):
        out.append(f'<details><summary>Best text so far ({e(best.split("~")[-1])})</summary><pre>{e(x["variants"][best])}</pre></details>')
    return ''.join(out)


AXIS = 0.3  # the score-difference axis of the bars: -0.3 .. +0.3

VERDICT_CLASS = {'helps': 'good', 'hurts': 'bad', 'no evidence': 'flat'}


CSS = """:root{--bg:#fbfbfa;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2de;--good:#1a7f4b;--bad:#b42318;--flat:#6b6b66;--ci:#2f5fb3;--noise:#ecebe7}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe7;--muted:#9a9993;--line:#2c2c2a;--good:#4cc38a;--bad:#f97066;--flat:#9a9993;--ci:#84adff;--noise:#262625}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{overflow-wrap:anywhere;max-width:1080px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:32px 0 8px} h3{font-size:15px;margin:20px 0 6px}
p{margin:4px 0 10px} .muted{color:var(--muted)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th{font-weight:600;font-size:13px;color:var(--muted)} td.n{text-align:right}
.good{color:var(--good);font-weight:600} .bad{color:var(--bad);font-weight:600} .flat{color:var(--flat)} td.nw{white-space:nowrap} td.sub{padding-left:1.6em;color:var(--muted)} pre{white-space:pre-wrap;font-size:13px;background:var(--line);padding:.8em;border-radius:6px} details{margin:.6em 0 1em} summary{cursor:pointer}
svg.bar{width:200px;height:14px;display:block} .scale{display:flex;justify-content:space-between;width:200px;font-size:11px;font-weight:400}
.wrap{overflow-x:auto} .noise{fill:var(--noise)} .zero{stroke:var(--muted);stroke-width:.6}
.ci{stroke:var(--ci);stroke-width:2.5} .pt{fill:var(--ci)}
.status{display:flex;gap:28px;flex-wrap:wrap;padding:12px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.status div span{display:block;font-size:12px;color:var(--muted)}
@media (max-width:720px){.hide-s{display:none}}
"""


def page(d):
    lease_ = d['lease']
    holder = (f'{e(lease_["holder"])} <span class="muted">({e(lease_["cls"])}{", idle" if lease_["idle"] else ""}'
              f'{", borrowed" if lease_["loan"] else ""})</span>') if lease_['holder'] else 'free'
    waiting = ', '.join(f'{e(w["name"])}{" (parked)" if w["parked"] else ""}' for w in lease_['waiting']) or 'nobody'
    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Skills lab</title><style>{CSS}</style></head><body><main>
<p style="float:right;margin:0"><a href="/live">Live trials →</a> · <a href="{PLAY_URL}">Builds →</a> · <a href="/studio">Studio →</a></p><a href="/">Workbench</a><h1>Skills lab</h1>
<p class="muted">Revision tests compare an edited skill with its original version. Other experiments compare each skill with no skill.
A gain must exceed the variation in repeated baseline runs to count as an improvement. Updated {e(d["at"])}.</p>
<div class="status"><div><span>GPU</span>{holder}</div><div><span>Waiting</span>{waiting}</div>
<div><span>Cells</span>{sum(c['done'] for c in d['cells'])} done, {sum(not c['done'] for c in d['cells'])} running or queued</div></div>"""]
    if d.get('alert'):
        parts.append(f'<p class="bad"><b>Trial setup broken:</b> {e(d["alert"])}. Runs are paused and retried hourly; '
                     'no score is recorded from runs without a model answer.</p>')
    parts.append(revision_panel(d.get("validity")))
    for r in d.get('replays', []):
        comparison = r['comparison']
        metrics = comparison['metrics']
        score = metrics['score']
        parts.append(f'<h2>Revision test · {e(r["name"])}</h2><p>{e(r.get("run", r["model"]))} · '
                     f'{len(r["tasks"])} tasks × {r["k"]} trials per revision · {e(comparison["verdict"])}</p>'
                     f'<p>Mean score before → after · {score["base_mean"]:.3f} → {score["arm_mean"]:.3f} '
                     f'(change {score["diff"]:+.3f}, 90% interval {score["low90"]:+.3f} to {score["high90"]:+.3f})</p>')
        costs = [f'{metrics[key]["diff"]:+,.1f} {label}' for key, label in COST if metrics[key]]
        if costs:
            parts.append('<p>Change per task · ' + ' · '.join(costs) + '</p>')
        parts.append('<details><summary>Verifier checks by task</summary>')
        for task, checks in r['changes'].items():
            parts.append(f'<p><b>{e(task)}</b> · ' + ' · '.join(
                f'{e(key)} {value:+.3f}' for key, value in checks.items()) + '</p>')
        parts.append('</details>')
    for x in d['experiments']:
        noise = x['noise']
        noise_text = (f'no-skill noise ±{noise["halfwidth"]:.3f} ({noise["tasks_that_vary"]:.0%} of tasks vary between runs)'
                      if noise else 'no-skill noise not measured yet (needs ≥2 runs per task)')
        room = x.get('headroom')
        if room:
            noise_text += (f' · headroom: no skill scores under 0.95 on {room["below_ceiling"]} of {room["tasks"]} tasks'
                           + (' (<span class="bad">mostly at the ceiling: little a skill can show</span>)' if room["below_ceiling"] < room["tasks"] / 2 else ''))
        parts.append(f'<h2>{e(x["name"])}</h2><p class="muted">{e(x["model"])} · {x["tasks"]} tasks · {x["trials"]} runs · {noise_text}' + (' · <b>partial</b>: includes the finished tasks of cells still running' if x.get('live') else '') + '</p>')
        if not x['arms']:
            parts.append('<p class="muted">Only the no-skill arm so far.</p>')
            continue
        parts.append('<div class="wrap"><table><thead><tr><th>Arm</th><th>Verdict</th><th>Score: skill − none, 90% interval; grey = noise'
                     f'<div class="scale"><span>−{AXIS}</span><span>0</span><span>+{AXIS}</span></div></th><th class="n">Δ score</th>'
                     '<th class="n" title="Smallest true gain this experiment detects 4 times in 5, and tasks a 0.1 gain would need">Can see</th><th class="n">Verified entry reads / open proxy</th>' + ''.join(f'<th class="n hide-s">Δ {e(label)}</th>' for _, label in COST) +
                     '</tr></thead><tbody>')
        for a in x['arms']:
            m = a['metrics']
            score = m.get('score')
            cost = ''.join(f'<td class="n hide-s">{_num((m.get(key) or {}).get("diff"), 0 if key != "turns" else 1)}</td>'
                           for key, _ in COST)
            opened = '–' if a.get('skill_opened_share') is None else f'{a["skill_opened_share"]:.0%}'
            verified = '–' if a.get('skill_read_verified_share') is None else f'{a["skill_read_verified_share"]:.0%}'
            parts.append(f'<tr><td><a href="/skill/{e(a["arm"])}">{e(a["arm"])}</a></td><td class="{VERDICT_CLASS.get(a["verdict"], "flat")}">{e(a["verdict"])}</td>'
                         f'<td>{interval_bar(score, noise)}</td><td class="n">{_num((score or {}).get("diff"))}</td>'
                         f'<td class="n">{see(a)}</td><td class="n">{verified} / {opened}</td>{cost}</tr>')
        parts.append('</tbody></table></div>')
    for x in d.get('explorations', []):
        parts.append(exploration(x))
    if d.get('skills'):
        parts.append('<h2>Skills</h2><p class="muted">Open one for its text, the skills it hands work to, and every result '
                     'against no skill and the other skills on the same tasks.</p><div class="wrap"><table><thead><tr>'
                     '<th>Arm</th><th class="n">Skills</th><th class="n">Words</th><th class="n">Runs</th></tr></thead><tbody>')
        for s in d['skills']:
            parts.append(f'<tr><td><a href="/skill/{e(s["arm"])}">{e(s["arm"])}</a></td><td class="n">{s["skills"] or "–"}</td>'
                         f'<td class="n">{s["words"]:,}</td><td class="n">{s["runs"]}</td></tr>')
        parts.append('</tbody></table></div>')
    healthy = [c for c in d['cells'] if c.get('health', {}).get('runs')]
    if healthy:
        bad = sum(c['health']['bad'] for c in healthy)
        parts.append(f'<h2>Run health</h2><details{" open" if bad else ""}><summary>{len(healthy)} cells · '
                     f'{sum(c["health"]["scored"] for c in healthy)} of {sum(c["health"]["runs"] for c in healthy)} runs scored'
                     f'{f" · <span class=bad>{bad} cells with over 10% unscored</span>" if bad else ""}</summary>'
                     '<div class="wrap"><table><thead><tr><th>Cell</th><th class="n">Runs</th><th class="n">Scored</th>'
                     '<th class="n">No model answer</th><th class="n">Timed out</th><th class="n" title="Timed out while other GPU work (factory, photos) went first: left out of the comparison and rerun">GPU queue</th><th class="n">No reward</th>'
                     '<th class="n">Other errors</th><th class="n" title="Task attempts thrown away and rerun because no run got a model answer">Void attempts</th></tr></thead><tbody>')
        for c in healthy:
            h = c['health']
            parts.append(f'<tr{" class=bad" if h["bad"] else ""}><td>{e(c["cell"])}</td><td class="n">{h["runs"]}</td>'
                         f'<td class="n">{h["scored"]}</td><td class="n">{h["void"]}</td><td class="n">{h["timeout"]}</td><td class="n">{h.get("gpu_wait", 0)}</td>'
                         f'<td class="n">{h["no_reward"]}</td><td class="n">{h["other"]}</td><td class="n">{h["void_attempts"]}</td></tr>')
        parts.append('</tbody></table></div></details>')
    up = d.get('upstream')
    if up:
        checked = time.strftime('%Y-%m-%d %H:%M', time.localtime(up.get('checked', 0)))
        parts.append(f'<h2>Upstream</h2><p class="muted">Skill sources the lab watches, checked {e(checked)}. A change in a '
                     'watched skill set is rerun on the build tasks beside the version before it and no skill.</p>'
                     '<div class="wrap"><table><thead><tr><th>Source</th><th>Latest commit</th><th>State</th></tr></thead><tbody>')
        for name, s in sorted((up.get('sources') or {}).items()):
            state = f'error: {s["error"]}' if s.get('error') else 'read'
            parts.append(f'<tr><td><a href="{e(s.get("url", ""))}">{e(name)}</a></td><td>{e((s.get("head") or "–")[:7])}</td>'
                         f'<td class="muted">{e(state)}</td></tr>')
        parts.append('</tbody></table></div>')
        watched = up.get('arms') or {}
        if watched:
            parts.append('<h3>Watched skill sets</h3><div class="wrap"><table><thead><tr><th>Set</th><th>Source</th>'
                         '<th>Newest version</th><th>State</th></tr></thead><tbody>')
            for name, a in sorted(watched.items()):
                current = a.get('arm')
                if a.get('commit') == 'pinned':
                    state = 'same as our pinned copy'
                elif a.get('experiment'):
                    x = read_json(LAB / 'experiments' / f'{a["experiment"]}.json', {}) or {}
                    state = f'changed upstream · regression run {a["experiment"]}: {x.get("stage", "queued")}'
                else:
                    state = 'first seen'
                link = f'<a href="/skill/{e(current)}">{e(current)}</a>' if current else e(name)
                parts.append(f'<tr><td>{e(name)}</td><td>{e(a.get("source", ""))}</td><td>{link}</td>'
                             f'<td class="muted">{e(state)}</td></tr>')
            parts.append('</tbody></table></div>')
        events = (up.get('events') or [])[-10:]
        if events:
            parts.append('<h3>Changes found</h3><div class="wrap"><table><thead><tr><th>When</th><th>Skill set</th>'
                         '<th>New version</th><th>Compared with</th><th>Experiment</th></tr></thead><tbody>')
            for ev in reversed(events):
                when = time.strftime('%Y-%m-%d %H:%M', time.localtime(ev.get('at', 0)))
                prev = ev.get('previous')
                parts.append(f'<tr><td>{e(when)}</td><td>{e(ev.get("arm"))}</td>'
                             f'<td><a href="/skill/{e(ev.get("variant"))}">{e(ev.get("variant"))}</a></td>'
                             f'<td>{f"<a href=/skill/{e(prev)}>{e(prev)}</a>" if prev else "–"}</td>'
                             f'<td>{e(ev.get("experiment") or "waits for the bench experiment")}</td></tr>')
            parts.append('</tbody></table></div>')
    parts.append('<h2>Published skills</h2>')
    if d['promotions']:
        parts.append('<table><thead><tr><th>Skill</th><th>When</th><th>Held-out gain</th></tr></thead><tbody>' + ''.join(
            f'<tr><td><a href="https://github.com/gradrix/skills/tree/main/skills/{e(p["skill"])}">{e(p["skill"])}</a></td>'
            f'<td>{e(p.get("at", ""))}</td><td>{e(p.get("note", ""))}</td></tr>' for p in d['promotions']) + '</tbody></table>')
    else:
        parts.append('<p class="muted">None yet. A skill is published to github.com/gradrix/skills only after it helps on the search '
                     'tasks and again on held-out tasks, exact entry delivery is verified in at least half the held-out runs, the AI judge does not rate it worse, and it '
                     'contains nothing private.</p>')
    parts.append('<h2>Cells</h2><div class="wrap"><table><thead><tr><th>Cell</th><th>Arm</th><th class="n">Runs</th><th>State</th>'
                 '<th class="hide-s">Started</th></tr></thead><tbody>')
    for c in reversed(d['cells']):
        progress = f'{c["tasks_done"]}/{c["tasks_total"]} tasks, ' if c.get("tasks_total") else ''
        state = 'done' if c['done'] else (f'{progress}{c["trials_done"]} runs' + (f' · done about {c["eta"]}' if c.get("eta") else ''))
        parts.append(f'<tr><td>{e(c["cell"])}</td><td>{e(c["arm"])}</td><td class="n">{c["rows"]}</td><td>{e(state)}</td>'
                     f'<td class="hide-s muted">{e((c["started"] or "")[:16].replace("T", " "))}</td></tr>')
    parts.append('</tbody></table></div></main></body></html>')
    return ''.join(parts)


def serve(bind, port):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import threading
    import play  # the builds gallery on its own port (its own origin: it serves model-written pages)
    threading.Thread(target=play.serve, args=(bind, int(os.environ.get('SKILLS_PLAY_PORT', port + 1)), LAB), daemon=True).start()
    from ops.skilllab.studio_http import Endpoints
    studio = Endpoints(LAB, lease)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            studio.handle(self)

        def do_GET(self):
            if self.path.startswith("/studio"):
                return studio.handle(self)
            path = self.path.split('?')[0]
            if path == '/health':
                body, kind = b'ok\n', 'text/plain'
            elif path == '/api.json':
                body, kind = json.dumps(data(), indent=1).encode(), 'application/json'
            elif path.startswith('/skill/'):
                import skillpage
                arm = unquote(path[len('/skill/'):])
                if not re.fullmatch(r'[\w.+~-]{1,120}', arm):
                    self.send_error(404)
                    return
                body, kind = skillpage.page(arm, cells(), LAB, CSS, PLAY_URL).encode(), 'text/html; charset=utf-8'
            elif path == '/live':
                import transcript
                body, kind = transcript.live_page(LAB, CSS).encode(), 'text/html; charset=utf-8'
            elif path.startswith('/trial/') and path.count('/') == 3:
                import transcript
                cell, trial = (unquote(x) for x in path[len('/trial/'):].split('/'))
                found = transcript.trial_page(LAB, cell, trial, CSS)
                if found is None:
                    self.send_error(404)
                    return
                body, kind = found.encode(), 'text/html; charset=utf-8'
            elif path == '/':
                body, kind = Path(__file__).with_name('workbench.html').read_bytes(), 'text/html; charset=utf-8'
                body = body.replace(b'<!--continuous-->', projection.continuous(Path.home()/'.local/state/gflo-continuous', 'skills'))
            elif path == '/workbench.json':
                import workbench
                body, kind = json.dumps(workbench.snapshot(sys.modules[__name__])).encode(), 'application/json'
            elif path == '/benchmarks':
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



def see(comparison):
    """The experiment's resolution for an arm: the smallest gain it can detect, and the tasks a 0.1 gain needs."""
    r = comparison.get('resolution')
    if not r:
        return '–'
    return f'<span title="a gain of {r["target"]} would need about {r["tasks_for_target"]} tasks at this spread">≥ {r["min_effect"]:.2f}</span>'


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
