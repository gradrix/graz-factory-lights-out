"""Per-skill pages of the skills lab view (/skill/<arm>): what the skill is and how it did.

An arm is what a cell offers the agent: one skill or several (arms.json), or an explored text variant
(LAB/variants/<arm>/). The page shows, for that arm:
  - each skill's text, size, its own files (references, scripts) and the other skills it hands work to;
  - every experiment it ran in: all arms of that experiment side by side against no skill (score with the paired
    90% interval, cost differences, verified entry reads and the legacy open proxy), so it reads against the base model and
    against the other skills on the same tasks;
  - task by task: no-skill mean, this arm's mean and the difference;
  - its latest runs with the checks they failed, linked to the built app for build tasks.
Rows come from view.cells(), so running cells count with their finished tasks, as on the home page.
"""
import html
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

import lab

OPS = Path(__file__).resolve().parents[1]
ARMS = Path(__file__).resolve().parent / 'arms.json'
BUILD = 'skilllab-build/'
COST = (('turns', 'turns', 1), ('tool_calls', 'tool calls', 0), ('tokens_in', 'tokens in', 0), ('agent_s', 'seconds', 0))


def e(value):
    return html.escape(str(value), quote=True)


def _front(text):
    m = re.match(r'---\n(.*?)\n---\n', text, re.S)
    meta = dict(re.findall(r'^(\w+):\s*(.*)$', m.group(1), re.M)) if m else {}
    return meta, text[m.end():] if m else text


def skill_dirs(arm, lab_dir, cells=()):
    """Directories of the skills an arm offers: from arms.json, else an explored variant's directory."""
    base = arm.split('+')[0]
    try:
        arms = json.loads(ARMS.read_text())['arms']
    except (OSError, ValueError, KeyError):
        arms = {}
    if base not in arms and ("-only-" in base or "-without-" in base):
        from ops.skilllab.components import registry
        arms = registry()
    if base in arms:
        return [OPS / d for d in arms[base]]
    variant = Path(lab_dir) / 'variants' / base
    if variant.is_dir():
        return sorted(p for p in variant.iterdir() if (p / 'SKILL.md').exists())
    return []


def describe(dirs):
    """Each skill: name, description, words, text, own files, and the skills it names (dependencies)."""
    known = set()
    for d in dirs:
        known.add(d.name)
    try:
        for ds in json.loads(ARMS.read_text())['arms'].values():
            known.update(Path(x).name for x in ds)
    except (OSError, ValueError, KeyError):
        pass
    out = []
    for d in dirs:
        path = d / 'SKILL.md'
        if not path.exists():
            out.append({'name': d.name, 'missing': True})
            continue
        text = path.read_text(errors='replace')
        meta, body = _front(text)
        named = set(re.findall(r'\]\(\.\./([\w.-]+)/', body)) | set(re.findall(r'`([\w-]+)`', body))
        files = sorted(str(p.relative_to(d)) for p in d.rglob('*') if p.is_file() and p.name != 'SKILL.md'
                       and p.name not in ('LICENSE', 'SOURCE.md'))
        out.append({'name': meta.get('name', d.name), 'description': meta.get('description', ''), 'text': text,
                    'words': len(body.split()), 'files': files,
                    'uses': sorted(n for n in named if n in known and n != d.name and n != meta.get('name'))})
    return out


def _mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def groups(cells):
    """Rows grouped as the home page groups experiments: by task list and model."""
    out = defaultdict(list)
    for c in cells:
        out[(c['tasks_file'], c['model'])].append(c)
    return out


def _n(v, digits=2):
    return '–' if v is None else f'{v:+,.{digits}f}' if digits else f'{v:+,.0f}'


def section(name, group, arm, play_url):
    rows = [r for c in group for r in c['rows']]
    arms = sorted({r['arm'] for r in rows})
    if arm not in arms:
        return ''
    parts = [f'<h2>{e(name)}</h2>']
    tasks = len({r['task'] for r in rows})
    parts.append(f'<p class="muted">{tasks} tasks · {len(rows)} runs · every arm against no skill on the same tasks'
                 + (' · <b>partial</b>: includes cells still running' if any(c.get('live') for c in group) else '') + '</p>')
    parts.append('<div class="wrap"><table><thead><tr><th>Arm</th><th class="n">Runs</th><th class="n">Mean score</th><th class="n">No skill, same tasks</th>'
                 '<th class="n">Δ score</th><th>90% interval</th><th>Verdict</th><th class="n">Verified entry reads / open proxy</th>'
                 + ''.join(f'<th class="n hide-s">Δ {label}</th>' for _, label, _ in COST) + '</tr></thead><tbody>')
    for a in ['none'] + [x for x in arms if x != 'none']:
        mine = [r for r in rows if r['arm'] == a]
        mean = _mean(r.get('score') for r in mine)
        strong = ' style="font-weight:600"' if a == arm else ''
        link = f'<a href="/skill/{e(a)}">{e(a)}</a>' if a != 'none' else 'none (base model)'
        if a == 'none':
            parts.append(f'<tr{strong}><td>{link}</td><td class="n">{len(mine)}</td><td class="n">{_num(mean)}</td>'
                         '<td class="n">–</td>'
                         '<td class="n">–</td><td>–</td><td>–</td><td class="n">–</td>'
                         + ''.join('<td class="n hide-s">–</td>' for _ in COST) + '</tr>')
            continue
        cmp_ = lab.compare(rows, a)
        mine_tasks = {r['task'] for r in mine}
        base_same = _mean(r.get('score') for r in rows if r['arm'] == 'none' and r['task'] in mine_tasks)
        m = cmp_['metrics']
        score = m.get('score') or {}
        interval = f'{_n(score.get("low90"))} to {_n(score.get("high90"))}' if score else '–'
        opened = '–' if cmp_.get('skill_opened_share') is None else f'{cmp_["skill_opened_share"]:.0%}'
        verified = '–' if cmp_.get('skill_read_verified_share') is None else f'{cmp_["skill_read_verified_share"]:.0%}'
        parts.append(f'<tr{strong}><td>{link}</td><td class="n">{len(mine)}</td><td class="n">{_num(mean)}</td>'
                     f'<td class="n muted">{_num(base_same)}</td>'
                     f'<td class="n">{_n(score.get("diff"))}</td><td class="muted">{interval}</td>'
                     f'<td>{e(cmp_["verdict"])}{_res(cmp_)}</td><td class="n">{verified} / {opened}</td>'
                     + ''.join(f'<td class="n hide-s">{_n((m.get(k) or {}).get("diff"), d)}</td>' for k, _, d in COST)
                     + '</tr>')
    parts.append('</tbody></table></div>')
    by_task = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by_task[r['task']][r['arm']].append(r.get('score'))
    parts.append(f'<h3>Task by task · {e(arm)} against no skill</h3><div class="wrap"><table><thead><tr><th>Task</th>'
                 '<th class="n">No skill</th><th class="n">This arm</th><th class="n">Difference</th></tr></thead><tbody>')
    for task in sorted(by_task):
        base, own = _mean(by_task[task].get('none', [])), _mean(by_task[task].get(arm, []))
        diff = own - base if base is not None and own is not None else None
        cls = 'good' if diff is not None and diff > 0.05 else 'bad' if diff is not None and diff < -0.05 else ''
        parts.append(f'<tr><td>{e(task.split("/")[-1])}</td>'
                     f'<td class="n">{_num(base)} <span class="muted">({len(by_task[task].get("none", []))})</span></td>'
                     f'<td class="n">{_num(own)} <span class="muted">({len(by_task[task].get(arm, []))})</span></td>'
                     f'<td class="n {cls}">{_n(diff)}</td></tr>')
    parts.append('</tbody></table></div>')
    own_runs = [(c, r) for c in group for r in c['rows'] if r['arm'] == arm]
    if own_runs:
        parts.append('<details><summary>Runs of this arm</summary><div class="wrap"><table><thead><tr><th>Task</th>'
                     '<th>Run</th><th class="n">Score</th><th>Checks below 1</th><th class="n">Turns</th>'
                     '<th class="n">Tokens in</th><th class="n">Seconds</th></tr></thead><tbody>')
        for c, r in own_runs:
            trial = str(r.get('trial', ''))
            short = e(trial.rsplit('__', 1)[-1])
            link = (f'<a href="{e(play_url)}{e(c["cell"])}/{e(trial)}/">{short}</a>'
                    if str(r.get('task', '')).startswith(BUILD) else short)
            failed = ' · '.join(f'{e(k)} {v:.2f}' for k, v in (r.get('dims') or {}).items() if v < 1)
            parts.append(f'<tr><td>{e(str(r.get("task", "")).split("/")[-1])}</td><td>{link}</td>'
                         f'<td class="n">{_num(r.get("score"))}</td><td class="muted">{failed or "none"}</td>'
                         f'<td class="n">{e(r.get("turns"))}</td><td class="n">{e(r.get("tokens_in"))}</td>'
                         f'<td class="n">{e(r.get("agent_s"))}</td></tr>')
        parts.append('</tbody></table></div></details>')
    return ''.join(parts)


def _num(v):
    return '–' if v is None else f'{v:.2f}'


def page(arm, cells, lab_dir, style, play_url):
    skills = describe(skill_dirs(arm, lab_dir, cells))
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
             f'initial-scale=1"><title>{e(arm)} · Skills lab</title><style>{style}'
             'pre{white-space:pre-wrap;background:var(--noise);padding:12px;border-radius:6px;font-size:13px}'
             '.chips span{display:inline-block;border:1px solid var(--line);border-radius:10px;padding:0 8px;margin:2px;'
             'font-size:12px}</style></head><body><main>',
             f'<p><a href="/">← Skills lab</a></p><h1>{e(arm)}</h1>']
    if not skills:
        parts.append('<p class="muted">No skill text found for this arm (not in arms.json and no explored variant).</p>')
    total = sum(s.get('words', 0) for s in skills)
    if len(skills) > 1:
        parts.append(f'<p class="muted">{len(skills)} skills offered together · {total:,} words in their SKILL.md files</p>')
    for s in skills:
        if s.get('missing'):
            parts.append(f'<h2>{e(s["name"])}</h2><p class="muted">SKILL.md missing</p>')
            continue
        parts.append(f'<h2>{e(s["name"])}</h2><p>{e(s["description"])}</p><p class="muted">{s["words"]:,} words'
                     + (f' · {len(s["files"])} more files it can open' if s['files'] else '') + '</p>')
        if s['uses']:
            parts.append('<p class="chips">Hands work to: ' + ''.join(f'<span>{e(u)}</span>' for u in s['uses']) + '</p>')
        if s['files']:
            parts.append('<p class="chips">Files: ' + ''.join(f'<span>{e(f)}</span>' for f in s['files'][:40]) + '</p>')
        parts.append(f'<details><summary>Text</summary><pre>{e(s["text"])}</pre></details>')
    parts.append(versions(arm, lab_dir))
    shown = 0
    for (tasks_file, model), group in groups(cells).items():
        text = section(f'{Path(tasks_file or "?").stem} · {model}', group, arm, play_url)
        if text:
            parts.append(text)
            shown += 1
    if not shown:
        parts.append('<h2>Results</h2><p class="muted">No runs of this arm yet.</p>')
    parts.append('</main></body></html>')
    return ''.join(parts)


def arms_index(cells):
    """Every arm in arms.json or with runs: number of runs and words, for the home page's skill list."""
    try:
        arms = json.loads(ARMS.read_text())['arms']
    except (OSError, ValueError, KeyError):
        arms = {}
    runs = defaultdict(int)
    for c in cells:
        for r in c['rows']:
            runs[r['arm']] += 1
    out = []
    for name in sorted(set(arms) | set(runs)):
        if name == 'none':
            continue
        words = sum(s.get('words', 0) for s in describe([OPS / d for d in arms.get(name.split('+')[0], [])]))
        out.append({'arm': name, 'skills': len(arms.get(name.split('+')[0], [])), 'words': words, 'runs': runs.get(name, 0)})
    return out


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def pinned_commit(dirs):
    """The upstream commit of our pinned copy, from the SOURCE.md beside its skill directories."""
    for d in dirs:
        text = (Path(d).parent / 'SOURCE.md')
        if text.exists():
            m = re.search(r'commit ([0-9a-f]{40})', text.read_text())
            if m:
                return m.group(1)
    return None


def lineage(arm, lab_dir):
    """Where an arm's text comes from (upstream.json) and the newest version the lab has seen of that skill set."""
    config = _read_json(Path(__file__).resolve().parent / 'upstream.json', {})
    state = _read_json(Path(lab_dir) / 'upstream' / 'state.json', {})
    base = arm.split('+')[0]
    for source in config.get('sources', []):
        watched = source.get('watch', [])
        if 'each' in source and base.startswith('own-'):
            watched = [{'arm': base.split('~')[0]}]
        for w in watched:
            name = w['arm']
            if base != w.get('pinned') and base != name and not base.startswith(name + '~'):
                continue
            a = (state.get('arms') or {}).get(name, {})
            src = (state.get('sources') or {}).get(source['name'], {})
            this = base.split('~', 1)[1] if '~' in base else pinned_commit(skill_dirs(arm, lab_dir))
            return {'url': source['url'], 'watch': name, 'this_commit': this, 'pinned': '~' not in base,
                    'latest': a.get('arm'), 'latest_commit': a.get('commit'), 'experiment': a.get('experiment'),
                    'head': src.get('head'), 'error': src.get('error'), 'checked': state.get('checked'),
                    'events': [ev for ev in state.get('events') or [] if ev.get('arm') == name]}
    return None


def text_diff(old_dirs, new_dirs, limit=400):
    """Unified diff of two versions of a skill set, file by file (agents/ stubs and licences left out)."""
    import difflib

    def files(dirs):
        out = {}
        for d in dirs:
            for p in sorted(Path(d).rglob('*')):
                rel = p.relative_to(d)
                if p.is_file() and not any(x in ('agents', 'LICENSE', 'SOURCE.md', '__pycache__') for x in rel.parts):
                    out[f'{Path(d).name}/{rel}'] = p.read_text(errors='replace').splitlines()
        return out
    old, new = files(old_dirs), files(new_dirs)
    lines = []
    for name in sorted(set(old) | set(new)):
        lines += difflib.unified_diff(old.get(name, []), new.get(name, []), f'a/{name}', f'b/{name}', lineterm='', n=1)
    return lines[:limit], len(lines) > limit


def _stage(lab_dir, experiment):
    x = _read_json(Path(lab_dir) / 'experiments' / f'{experiment}.json', {}) if experiment else {}
    return x.get('stage')


def versions(arm, lab_dir):
    """The Versions section of a skill page: source, this version, the newest one seen, and the text changes."""
    info = lineage(arm, lab_dir)
    if not info:
        return ''
    import time
    url = info['url'].rstrip('/')

    def commit(sha):
        if not sha or sha == 'pinned':
            return '–'
        return f'<a href="{e(url)}/commit/{e(sha)}">{e(sha[:7])}</a>'
    checked = time.strftime('%Y-%m-%d %H:%M', time.localtime(info['checked'])) if info.get('checked') else 'not yet'
    parts = ['<h2>Versions</h2>',
             f'<p>Source <a href="{e(url)}">{e(url)}</a> · this text: '
             + (f'our pinned copy of {commit(info["this_commit"])}' if info['pinned'] else f'upstream {commit(info["this_commit"])}')
             + f' · newest upstream commit {commit(info["head"])} (checked {e(checked)})'
             + (f' · <span class="bad">last check failed: {e(info["error"])}</span>' if info.get('error') else '') + '</p>']
    latest = info.get('latest')
    if latest and latest != arm.split('+')[0]:
        stage = _stage(lab_dir, info.get('experiment'))
        parts.append(f'<p><b>A newer version exists:</b> <a href="/skill/{e(latest)}">{e(latest)}</a>'
                     + (f' · regression run {e(info["experiment"])}: {e(stage or "queued")}' if info.get('experiment') else '')
                     + (f' · <a href="{e(url)}/compare/{e(info["this_commit"])}...{e(info["latest_commit"])}">compare on GitHub</a>'
                        if info.get('this_commit') and info.get('latest_commit') not in (None, 'pinned') else '') + '</p>')
        diff, cut = text_diff(skill_dirs(arm, lab_dir), skill_dirs(latest, lab_dir))
        if diff:
            body = '\n'.join(f'<span class="good">{e(l)}</span>' if l.startswith('+') and not l.startswith('+++')
                             else f'<span class="bad">{e(l)}</span>' if l.startswith('-') and not l.startswith('---')
                             else e(l) for l in diff)
            parts.append(f'<details open><summary>What changed in the text ({len(diff)} diff lines'
                         f'{", cut" if cut else ""})</summary><pre>{body}</pre></details>')
    elif latest:
        parts.append('<p>This is the newest version the lab has seen.</p>')
    if info['events']:
        parts.append('<div class="wrap"><table><thead><tr><th>Found</th><th>Version</th><th>Compared with</th>'
                     '<th>Regression run</th></tr></thead><tbody>')
        for ev in reversed(info['events']):
            when = time.strftime('%Y-%m-%d %H:%M', time.localtime(ev.get('at', 0)))
            prev = ev.get('previous')
            parts.append(f'<tr><td>{e(when)}</td><td><a href="/skill/{e(ev["variant"])}">{e(ev["variant"])}</a></td>'
                         f'<td>{f"<a href=/skill/{e(prev)}>{e(prev)}</a>" if prev else "–"}</td>'
                         f'<td>{e(ev.get("experiment") or "–")}: {e(_stage(lab_dir, ev.get("experiment")) or "–")}</td></tr>')
        parts.append('</tbody></table></div>')
    return ''.join(parts)


def _res(comparison):
    r = comparison.get('resolution')
    return (f'<br><span class="muted">sees ≥ {r["min_effect"]:.2f}; 0.1 needs ~{r["tasks_for_target"]} tasks</span>'
            if r else '')
