#!/usr/bin/env python3
"""Skill exploration (unit 31): which parts of a skill's text change what, and can a rewrite do better.

  skillexplore.py new NAME --skill ARM --base EXPERIMENT [--n 12] [--k 3] [--generations 3] [--proposals 3]
  skillexplore.py new NAME --scratch SKILL_NAME --base EXPERIMENT [--words 400] [...]   (a new skill from nothing)
  skillexplore.py propose --lab LAB --experiment NAME      (run by runner.sh inside a GPU lease)
  skillexplore.py units SKILL.md                            (print the units a skill splits into)

An exploration is an experiment of kind "explore" (LAB/experiments/NAME.json), driven by labplan.py next:
  deps       waits until the base experiment's search cells for `none` and the skill are finished (their runs are the
             baselines, never rerun); then picks the screening tasks: the search tasks where those runs vary or sit
             between 0 and 1, most informative first (a task every arm always passes says nothing);
  items      one variant per item (numbered or bulleted entry, else paragraph) with that item removed, each run on the
             screening tasks; effect of an item = full skill minus the variant, paired by task;
  sentences  for the items whose removal moved the score (p >= 0.8 either way) or cost (turns or input tokens by 15% or
             more), one variant per sentence of that item;
  prune      the units whose removal improved the score (p_above_0 >= 0.8, diff > 0) are removed together and screened;
  rewrite    qwen4 (the model the skill is for) reads the current best text and its failed runs and proposes rewrites;
             each is screened; a proposal that beats its parent (p_above_0 >= 0.8, diff > 0) becomes the parent; up to
             --generations rounds, stopping early when no proposal wins;
  confirm    the best text, if it is not the original, goes through a normal experiment NAME-confirm (search on all
             tasks reusing the base `none` runs, held-out, judge, promotion);
  scratch    (--scratch) deps needs only `none`; there is nothing to take apart, so generation 1 is qwen4 writing
             new skills (description and body) from the failed runs of `none`, screened against `none`; later
             generations rewrite the best one as above, and the confirmation and promotion are the same;
  done       x['results'] holds the effect of every unit and proposal (shown on the lab view).
Variant skills live in LAB/variants/<arm>/<skill>/SKILL.md (the original frontmatter, so the name and the description
that decides whether the model opens it stay the same). Arm names: SKILL~-i2 (item 2 removed), SKILL~-s2.3 (sentence 3
of item 2), SKILL~p (pruned), SKILL~r1.2 (generation 1, proposal 2).
"""
import argparse
import json
import os
import re
import statistics
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab  # noqa: E402

LAB = Path(os.environ.get('SKILLS_LAB', Path.home() / 'skills-lab'))
SIGNAL_P = 0.8  # p_above_0 at or above this (or at or below 1 - this) counts as a direction
COST_SHARE = 0.15  # a change of turns or input tokens by this share of the baseline counts as an effect
ITEM = re.compile(r'^(\s*)(\d+\.|[-*])\s+')
LABEL = re.compile(r'^(\*\*[^*]+\*\*)\s*')
SENTENCE = re.compile(r'(?<=[.!?])\s+(?=[A-Z(`"*])')


# ---------- text ----------

def split_skill(text):
    """(frontmatter, prefix lines, items, suffix lines); an item is (marker, label, [sentences]). Items are numbered or
    bulleted entries (continuation lines indented); a skill without a list has its paragraphs as items. Headings and
    text before the first item stay as the prefix, anything after the list as the suffix; neither is ever removed."""
    front = ''
    if text.startswith('---'):
        end = text.index('\n---', 3) + 4
        front, text = text[:end], text[end:]
    lines = text.split('\n')
    has_items = any(ITEM.match(line) for line in lines)
    blocks, prefix, suffix, current = [], [], [], None
    for line in lines:
        heading = line.lstrip().startswith('#')
        if has_items and ITEM.match(line):
            m = ITEM.match(line)
            current = [m.group(2), line[m.end():].strip()]
            blocks.append(current)
        elif has_items and current is not None and line.startswith((' ', '\t')) and line.strip():
            current[1] += ' ' + line.strip()
        elif not has_items and line.strip() and not heading:
            if current is None:
                current = ['', line.strip()]
                blocks.append(current)
            else:
                current[1] += ' ' + line.strip()
        else:
            if line.strip():
                current = None
            elif not has_items:
                current = None
            (suffix if blocks else prefix).append(line)
    items = []
    for marker, body in blocks:
        m = LABEL.match(body)
        label, rest = (m.group(1), body[m.end():]) if m else ('', body)
        items.append((marker, label, [s.strip() for s in SENTENCE.split(rest.strip()) if s.strip()]))
    return front, prefix, items, suffix


def render(front, prefix, items, suffix):
    out, number = [], 0
    for marker, label, sentences in items:
        if not sentences:
            continue
        number += 1
        mark = f'{number}.' if marker.endswith('.') else (marker or '')
        body = ' '.join(([label] if label else []) + sentences)
        out.append(f'{mark} {body}' if mark else body)
    sep = '\n' if any(m for m, _, _ in items) else '\n\n'
    pre = '\n'.join(prefix).strip('\n')
    post = '\n'.join(suffix).strip('\n')
    return (front + '\n\n' if front else '') + '\n\n'.join(p for p in (pre, sep.join(out), post) if p) + '\n'


def units(text):
    """[(unit id, text)] for items ('i2') and sentences ('s2.3'), numbered from 1."""
    _, _, items, _ = split_skill(text)
    out = []
    for i, (_, label, sentences) in enumerate(items, 1):
        out.append((f'i{i}', ' '.join(([label] if label else []) + sentences)))
        if len(sentences) > 1:
            out += [(f's{i}.{j}', s) for j, s in enumerate(sentences, 1)]
    return out


def without(text, unit):
    front, prefix, items, suffix = split_skill(text)
    items = [list(x) for x in items]
    for u in unit.split('+'):
        if u.startswith('i'):
            items[int(u[1:]) - 1][2] = []
        else:
            i, j = (int(n) for n in u[1:].split('.'))
            items[i - 1][2] = [s if n != j else None for n, s in enumerate(items[i - 1][2], 1)]
    items = [(m, lbl, [s for s in ss if s is not None]) for m, lbl, ss in items]
    return render(front, prefix, items, suffix)


def frontmatter_and_body(text):
    if text.startswith('---'):
        end = text.index('\n---', 3) + 4
        return text[:end], text[end:]
    return '', text


# ---------- lab state ----------

def skill_dir(arm):
    """The skill directory (relative to ops/) of an arms.json arm with exactly one skill."""
    dirs = json.loads((Path(__file__).resolve().parent / 'arms.json').read_text())['arms'][arm]
    if len(dirs) != 1:
        raise ValueError(f'arm {arm} has {len(dirs)} skills; exploration takes one')
    return Path(__file__).resolve().parents[1] / dirs[0]


def original(x):
    if x.get('scratch'):  # written from nothing: the starting point is no skill at all
        return ''
    return (skill_dir(x['skill']) / 'SKILL.md').read_text()


def prefix(x):
    """The arm names' stem: the skill explored, or the name of the skill written from scratch."""
    return x.get('scratch') or x['skill']


def write_variant(lab_dir, x, arm, text):
    d = Path(lab_dir) / 'variants' / arm / (x['scratch'] if x.get('scratch') else skill_dir(x['skill']).name)
    d.mkdir(parents=True, exist_ok=True)
    (d / 'SKILL.md').write_text(text)
    x.setdefault('variants', {})[arm] = text
    return d


def text_of(lab_dir, x, arm):
    return original(x) if arm == x['skill'] else x['variants'][arm]


def base_of(lab_dir, x):
    """The base experiment: its suite, lane and model carry over to the screening cells and the confirmation."""
    path = Path(lab_dir) / 'experiments' / f'{x["base"]}.json'
    return json.loads(path.read_text()) if path.exists() else {}


def carried(lab_dir, x):
    base = base_of(lab_dir, x)
    return {k: base[k] for k in ('suite', 'model') if base.get(k)}


def baseline_dirs(lab_dir, x):
    import labplan
    return {a: labplan.cell_dir(lab_dir, x['base'], 'search', a) for a in ('none', x['skill'])}


def screen_tasks(rows_, arms, n):
    """The n most informative tasks: scores that vary or sit strictly between 0 and 1 first, then unsolved ones,
    then always-solved ones."""
    per = {}
    for r in rows_:
        if r['arm'] in arms and r.get('score') is not None:
            per.setdefault(r['task'], []).append(float(r['score']))
    def key(task):
        v = per[task]
        mean, spread = statistics.fmean(v), statistics.pvariance(v)
        tier = 0 if spread > 0 or 0 < mean < 1 else (1 if mean == 0 else 2)
        return (tier, -spread, abs(mean - 0.5), task)
    return sorted(per, key=key)[:n]


def all_rows(lab_dir, x):
    """Baseline rows (none, full skill) on the screening tasks plus every screened variant's rows."""
    import labplan
    tasks = set(x['screen'])
    out = []
    for d in baseline_dirs(lab_dir, x).values():
        out += [r for r in lab._read_rows([d / 'rows.jsonl']) if r['task'].split('/')[-1] in tasks]
    for arm in x.get('screened', []):
        f = labplan.cell_dir(lab_dir, x['name'], 'screen', arm) / 'rows.jsonl'
        if f.exists():
            out += lab._read_rows([f])
    for r in out:
        r['task'] = r['task'].split('/')[-1]
    return out


def effect(rows_, arm, base):
    """The comparison of arm against base on the screening tasks, with the cost changes as shares of the base."""
    c = lab.compare(rows_, arm, base)
    m = c['metrics']
    share = {}
    for metric in ('turns', 'tokens_in', 'agent_s'):
        p = m.get(metric)
        share[metric] = round(p['diff'] / p['base_mean'], 3) if p and p['base_mean'] else None
    s = m['score'] or {}
    return {'diff': s.get('diff'), 'low90': s.get('low90'), 'high90': s.get('high90'), 'p_above_0': s.get('p_above_0'),
            'tasks_changed': s.get('tasks_changed'), 'cost_share': share, 'opened_proxy': c['skill_opened_share'],
            'skill_read_verified_share': c['skill_read_verified_share'],
            'noise': (c['noise'] or {}).get('halfwidth'), 'verdict': c['verdict']}


def beyond_noise(e):
    """The score difference is larger than the base arm's own split-half noise (unknown noise: never)."""
    return e.get('diff') is not None and e.get('noise') is not None and abs(e['diff']) > e['noise']


def moved(e):
    """A direction in score (p at least SIGNAL_P either way and beyond noise) or a cost change of COST_SHARE.
    p alone is not enough: with 12 tasks a variant with no effect reaches p >= 0.8 or <= 0.2 about 40% of the time."""
    p = e.get('p_above_0')
    cost = [abs(v) for v in (e['cost_share'].get('turns'), e['cost_share'].get('tokens_in')) if v is not None]
    return (p is not None and (p >= SIGNAL_P or p <= 1 - SIGNAL_P) and beyond_noise(e)) or \
        any(v >= COST_SHARE for v in cost)


def better(e):
    return e.get('p_above_0') is not None and e['p_above_0'] >= SIGNAL_P and (e.get('diff') or 0) > 0 and \
        beyond_noise(e)


# ---------- stages ----------

def queue(lab_dir, x, variants):
    """variants: {arm: text}; written and queued for screening."""
    for arm, text in variants.items():
        write_variant(lab_dir, x, arm, text)
    x['pending'] = list(variants)


def next_action(lab_dir, x):
    import labplan
    name, stage, skill = x['name'], x['stage'], x['skill']
    if stage == 'deps':
        dirs = baseline_dirs(lab_dir, x)
        missing = [a for a, d in dirs.items() if not labplan.finished(d)]
        if missing:
            return {'action': 'blocked', 'experiment': name, 'why': f'waits for {x["base"]} search cells {missing}'}
        rows_ = []
        for arm, d in dirs.items():
            rows_ += [dict(r, task=r['task'].split('/')[-1]) for r in lab._read_rows([d / 'rows.jsonl'])]
        x['screen'] = screen_tasks(rows_, set(dirs), x['n'])
        listing = Path(lab_dir) / 'lists' / f'{name}-screen.txt'
        listing.parent.mkdir(parents=True, exist_ok=True)
        listing.write_text(''.join(t + '\n' for t in x['screen']))
        if x.get('scratch'):  # nothing to take apart: the model writes the first texts from the failures of `none`
            x['parent'] = 'none'
            return start_rewrite(lab_dir, x, 1)
        text = original(x)
        x['units'] = dict(units(text))
        queue(lab_dir, x, {f'{skill}~-{u}': without(text, u) for u, _ in units(text) if u.startswith('i')})
        x['stage'] = 'items'
        return next_action(lab_dir, x)
    if stage in ('items', 'sentences', 'prune') or stage.startswith('rewrite'):
        if x['pending'] == ['?propose']:
            return {'action': 'propose', 'experiment': name, 'generation': int(stage[len('rewrite'):])}
        for arm in x['pending']:
            d = labplan.cell_dir(lab_dir, name, 'screen', arm)
            if not labplan.finished(d):
                return {'action': 'cell', 'experiment': name, 'split': 'screen', 'arm': arm, 'out': str(d),
                        'tasks': str(Path(lab_dir) / 'lists' / f'{name}-screen.txt'), 'n': len(x['screen']),
                        'k': x['k'], 'skills': str(Path(lab_dir) / 'variants' / arm), **carried(lab_dir, x)}
        x['screened'] = x.get('screened', []) + [a for a in x['pending'] if a not in x.get('screened', [])]
        rows_ = all_rows(lab_dir, x)
        results = x.setdefault('results', {})
        if stage in ('items', 'sentences'):
            # removing a unit: its effect is the full skill against the variant (positive = the unit helps)
            for arm in x['pending']:
                e = effect(rows_, arm, skill)
                unit = arm.split('~-', 1)[1]
                results.setdefault('units', {})[unit] = dict(e, removal_diff=e['diff'], text=x['units'].get(unit),
                                                             vs_none=effect(rows_, arm, 'none')['diff'])
            x['pending'] = []
            if stage == 'items':
                text = original(x)
                chosen = [u for u, _ in units(text) if u.startswith('s')
                          and moved(results['units'][f'i{u[1:].split(".")[0]}'])]
                if chosen:
                    queue(lab_dir, x, {f'{skill}~-{u}': without(text, u) for u in chosen})
                    x['stage'] = 'sentences'
                    return next_action(lab_dir, x)
            removable = removals(results['units'])
            x['removed'] = removable
            if removable:
                queue(lab_dir, x, {f'{skill}~p': without(original(x), '+'.join(removable))})
                x['stage'] = 'prune'
                return next_action(lab_dir, x)
            x['parent'] = skill
            return start_rewrite(lab_dir, x, 1)
        if stage == 'prune':
            arm = x['pending'][0]
            results['pruned'] = dict(effect(rows_, arm, skill), arm=arm, removed=x['removed'])
            x['pending'] = []
            x['parent'] = arm if better(results['pruned']) else skill
            return start_rewrite(lab_dir, x, 1)
        generation = int(stage[len('rewrite'):])
        parent = x['parent']
        rounds = results.setdefault('rewrites', [])
        scored = []
        for arm in x['pending']:
            e = dict(effect(rows_, arm, parent), arm=arm, parent=parent, generation=generation,
                     vs_original=effect(rows_, arm, skill)['diff'], vs_none=effect(rows_, arm, 'none')['diff'])
            rounds.append(e)
            scored.append(e)
        x['pending'] = []
        winners = sorted((e for e in scored if better(e)), key=lambda e: (-e['p_above_0'], -e['diff']))
        if winners and generation < x['generations']:
            x['parent'] = winners[0]['arm']
            return start_rewrite(lab_dir, x, generation + 1)
        if winners:
            x['parent'] = winners[0]['arm']
        return finish(lab_dir, x)
    if stage == 'confirm':
        y = Path(lab_dir) / 'experiments' / f'{name}-confirm.json'
        if y.exists() and json.loads(y.read_text())['stage'] != 'done':
            return {'action': 'blocked', 'experiment': name, 'why': f'{name}-confirm running'}
        x['stage'] = 'done'
    return {'action': 'done', 'experiment': name, 'best': x.get('parent')}


def removals(unit_results):
    """Units whose removal made the skill better; a sentence inside an item that goes as a whole is not listed."""
    out = [u for u, e in unit_results.items() if e.get('removal_diff') is not None and better(e)]
    whole = {u for u in out if u.startswith('i')}
    return [u for u in out if not (u.startswith('s') and f'i{u[1:].split(".")[0]}' in whole)]


def start_rewrite(lab_dir, x, generation):
    x['stage'] = f'rewrite{generation}'
    x['pending'] = ['?propose']
    return next_action(lab_dir, x)


def finish(lab_dir, x):
    """The best text: a normal confirmation experiment when it is not the original, else done."""
    import labplan
    best = x['parent']
    if best == x['skill']:
        x['stage'] = 'done'
        return {'action': 'done', 'experiment': x['name'], 'best': best}
    y = {'name': f'{x["name"]}-confirm', 'arms': [best], 'n': None, 'k': x['k'], 'stage': 'search',
         'priority': x.get('priority', 0), 'reuse': {'search:none': str(baseline_dirs(lab_dir, x)['none'])},
         'lists': {'search': str(Path(lab_dir) / 'lists' / f'{x["base"]}-search.txt'),
                   'heldout': str(Path(lab_dir) / 'lists' / f'{x["base"]}-heldout.txt')},
         'skills': {best: str(Path(lab_dir) / 'variants' / best)}}
    base = base_of(lab_dir, x)
    y.update({k: base[k] for k in ('suite', 'model', 'lane', 'heldout_is_replication') if base.get(k)})
    labplan.save(lab_dir, y)
    x['stage'] = 'confirm'
    return next_action(lab_dir, x)


# ---------- proposals (qwen4) ----------

PROPOSER = """You improve an instruction file ("skill") that a coding agent reads before it works on a task. The agent is the
same model as you. Below are the current skill text and tasks where the agent, using it, scored below full marks,
with the checks it failed and the end of its final answer.

Write a better version of the skill body. Rules:
- Same purpose and scope; it must stay general, not about these particular tasks, and name no task, file or value
  from them.
- At most {words} words (the current text has {current}). Shorter is fine; every sentence must earn its place.
- Plain Markdown, a numbered list of short items. No frontmatter, no preamble, no closing remarks.
- Change what the failures suggest; keep what is not implicated.

Current skill:
<skill>
{body}
</skill>

Failed runs:
{failures}

Answer with the new skill body only."""


WRITER = """You write an instruction file ("skill") that a coding agent reads before it works on a task. The agent is the
same model as you. Below are tasks where the agent, working without any skill, scored below full marks, with the checks
it failed and the end of its final answer.

Write a skill that would have prevented these failures on tasks like them. Rules:
- General: about how to work, check and finish, not about these tasks; name no task, file, product or value from them.
- First line exactly `description: ` and one sentence saying when an agent should open this skill (the agent sees only
  this sentence when it decides). Then a blank line, then the body.
- Body: at most {words} words of plain Markdown, a numbered list of short, concrete items an agent can act on. No
  frontmatter, no title, no preamble, no closing remarks.

Failed runs:
{failures}

Answer with the description line and the body only."""


def written_description(answer):
    """(description, body) from a WRITER answer; description None when the first line is not a usable one."""
    text = re.sub(r'<think>.*?</think>', '', answer or '', flags=re.S).strip()
    first, _, rest = text.partition('\n')
    m = re.fullmatch(r'\**description:?\**:?\s*(.{20,400})', first.strip(), flags=re.I)
    if not m:
        return None, rest
    return m.group(1).strip().strip('"'), rest


def failures(lab_dir, x, arm, limit=6):
    """Up to limit failed screening runs of arm: the task's request start, the failed checks, the final answer end."""
    import labplan
    if arm == x['skill']:
        cells = [baseline_dirs(lab_dir, x)[arm]]
    else:
        cells = [labplan.cell_dir(lab_dir, x['name'], 'screen', arm)]
    rows_ = [r for d in cells for r in lab._read_rows([d / 'rows.jsonl'])
             if r['task'].split('/')[-1] in set(x['screen']) and (r.get('score') or 0) < 1]
    rows_.sort(key=lambda r: r.get('score') or 0)
    out = []
    for r in rows_[:limit]:
        trial = next((p for d in cells for p in (d / 'jobs').rglob(r['trial']) if p.is_dir()), None)
        final = ''
        if trial and (trial / 'agent' / 'trajectory.json').exists():
            steps = json.loads((trial / 'agent' / 'trajectory.json').read_text()).get('steps', [])
            final = str((steps[-1].get('message') if steps else '') or '')[-600:]
        failed = [k for k, v in (r.get('dims') or {}).items() if (v or 0) < 1]
        said = trial / 'verifier' / 'verifier-output.txt' if trial else None
        if said and said.exists():  # our own build checks name each failed check: what the agent got wrong exactly
            failed = [line[5:].split(' - Error')[0][:160] for line in said.read_text(errors='replace').splitlines()
                      if line.startswith('FAIL ')][:6] or failed
        request = ''
        suite = Path(base_of(lab_dir, x).get('suite') or Path(lab_dir) / 'suites' / 'skill2env-lite')
        task_dir = suite / r['task'].split('/')[-1]
        if (task_dir / 'instruction.md').exists():
            request = (task_dir / 'instruction.md').read_text()[:700]
        out.append(f'- score {r.get("score")}; failed checks: {", ".join(failed) or "none recorded"}\n'
                   f'  request (start): {request!r}\n  final answer (end): {final!r}')
    return '\n'.join(out) or '- (no failed runs recorded)'


def ask_model(prompt, url, key, model='qwen4-35b', timeout=900):
    body = json.dumps({'model': model, 'messages': [{'role': 'user', 'content': prompt}], 'temperature': 1.0,
                       'max_tokens': 8000}).encode()
    request = urllib.request.Request(url.rstrip('/') + '/v1/chat/completions', body,
                                     {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())['choices'][0]['message']['content']


def clean(answer, limit_words):
    text = re.sub(r'<think>.*?</think>', '', answer or '', flags=re.S).strip()
    text = re.sub(r'^```[a-z]*\n|\n```$', '', text).strip()
    if text.startswith('---') or '<skill>' in text:
        return None
    words = len(text.split())
    if words < 20 or words > limit_words:
        return None
    return text


def propose(lab_dir, x, ask):
    """Fill the current rewrite generation with up to x['proposals'] screened-to-be variants of the parent."""
    generation = int(x['stage'][len('rewrite'):])
    parent = x['parent']
    first = x.get('scratch') and parent == 'none'
    if first:
        front, body, words = None, '', x.get('words', 400)
        prompt = WRITER.format(words=words, failures=failures(lab_dir, x, parent, limit=10))
    else:
        front, body = frontmatter_and_body(text_of(lab_dir, x, parent))
        words = x.get('words') if x.get('scratch') else int(len(frontmatter_and_body(original(x))[1].split()) * 1.2)
        prompt = PROPOSER.format(words=words, current=len(body.split()), body=body.strip(),
                                 failures=failures(lab_dir, x, parent))
    variants, attempts = {}, 0
    while len(variants) < x['proposals'] and attempts < 2 * x['proposals']:
        attempts += 1
        answer = ask(prompt)
        head = front
        if first:
            description, answer = written_description(answer)
            head = f'---\nname: {x["scratch"]}\ndescription: {description}\n---' if description else None
        text = clean(answer, words)
        if head and text and text not in variants.values():
            variants[f'{prefix(x)}~r{generation}.{len(variants) + 1}'] = f'{head}\n\n{text}\n'
    x['proposer_attempts'] = x.get('proposer_attempts', 0) + attempts
    if variants:
        queue(lab_dir, x, variants)
    else:
        x['pending'] = []
        x.setdefault('results', {}).setdefault('rewrites', []).append(
            {'generation': generation, 'parent': parent, 'note': f'no usable proposal in {attempts} attempts'})
        finish(lab_dir, x)
    return list(variants)


def new(lab_dir, name, skill, base, n=12, k=3, generations=3, proposals=3, priority=1, scratch=None, words=400):
    import labplan
    x = {'name': name, 'kind': 'explore', 'skill': skill, 'base': base, 'n': n, 'k': k, 'generations': generations,
         'proposals': proposals, 'priority': priority, 'stage': 'deps'}
    if scratch:  # write a new skill from the failures of `none`, then improve it like any other
        if not re.fullmatch(r'[a-z][a-z0-9-]{2,40}', scratch):
            raise ValueError('a skill name is lowercase letters, digits and dashes')
        x.update(skill='none', scratch=scratch, words=words)
    else:
        skill_dir(skill)  # one skill, known arm
    lane = base_of(lab_dir, x).get('lane')
    if lane:
        x['lane'] = lane  # explored by the runner of the base experiment's lane
    labplan.save(lab_dir, x)
    return x


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--lab', default=str(LAB))
    sub = p.add_subparsers(dest='command', required=True)
    n = sub.add_parser('new')
    n.add_argument('name')
    n.add_argument('--skill', help='an arms.json arm with one skill, to take apart and rewrite')
    n.add_argument('--scratch', metavar='SKILL_NAME', help='write a new skill of this name from the failures of none')
    n.add_argument('--words', type=int, default=400, help='word limit of a skill written from scratch')
    n.add_argument('--base', required=True)
    n.add_argument('--n', type=int, default=12)
    n.add_argument('--k', type=int, default=3)
    n.add_argument('--generations', type=int, default=3)
    n.add_argument('--proposals', type=int, default=3)
    n.add_argument('--priority', type=int, default=1)
    pr = sub.add_parser('propose')
    pr.add_argument('--experiment', required=True)
    pr.add_argument('--url', default='http://127.0.0.1:18000')
    pr.add_argument('--key-file', default=str(Path.home() / '.local/state/gflo-router/api-key'))
    pr.add_argument('--model', default='qwen4-35b')
    u = sub.add_parser('units')
    u.add_argument('skill_md')
    a = p.parse_args(argv)
    if a.command == 'new':
        if bool(a.skill) == bool(a.scratch):
            p.error('give --skill or --scratch')
        print(json.dumps(new(a.lab, a.name, a.skill, a.base, a.n, a.k, a.generations, a.proposals, a.priority,
                             a.scratch, a.words)))
    elif a.command == 'units':
        for unit, text in units(Path(a.skill_md).read_text()):
            print(f'{unit:6} {text}')
    else:
        import labplan
        path = Path(a.lab) / 'experiments' / f'{a.experiment}.json'
        x = json.loads(path.read_text())
        key = Path(a.key_file).read_text().strip()
        made = propose(a.lab, x, lambda prompt: ask_model(prompt, a.url, key, a.model))
        labplan.save(a.lab, x)
        print(json.dumps({'proposals': made}))


if __name__ == '__main__':
    main()
