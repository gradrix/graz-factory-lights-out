"""Private skill registry, reproducible prompt trials and per-model releases."""
import copy
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import discovery

HERE = Path(__file__).parent


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def check(ok, message):
    if not ok:
        raise ValueError(message)


def string(value, limit=32000):
    check(isinstance(value, str) and 0 < len(value.strip()) <= limit, 'Missing or oversized text')
    return value


def slug(value):
    check(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}', string(value)), 'Use a short name with letters, digits, _ or -')
    return value


def number(value, lower, upper):
    check(type(value) is int and lower <= value <= upper, f'Expected a number from {lower} to {upper}')
    return value


def identifier(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:10]


def write(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(data)
    tmp.replace(path)


def registry():
    models = json.loads((HERE.parent/'models/registry.json').read_text())['models']
    result = []
    for name, spec in models.items():
        files = [Path.home()/'llm-models'/f for f in spec['files']]
        ready = all(f.is_file() for f in files) and [f.stat().st_size for f in files] == spec['sizes']
        result.append(dict(name=name, available=ready))
    for name in os.getenv('STUDIO_CLAUDE_MODELS', 'claude-sonnet-4-5').split(','):
        if name.startswith('claude-'):
            result.append(dict(name=name, available=bool(os.getenv('SKILLS_GATEWAY') and os.getenv('SKILLS_GATEWAY_TOKEN'))))
    return result


class Studio:
    def __init__(self, lab, models=None):
        self.lab = lab
        self.root = lab/'studio'
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.models = registry() if models is None else models
        self.file = self.root/'index.json'
        self.index = json.loads(self.file.read_text()) if self.file.exists() else dict(
            skills=[], suites=[], jobs=[], releases=[], automation=False, seen=[])
        for job in self.index['jobs']:
            interrupted = job['status'] == 'failed' and str(job.get('error')).startswith('Interrupted by restart. ')
            if job['status'] == 'running' or interrupted:  # a deploy restarts the view: run the job again, twice at most
                local = job.get("models") and all(not m.startswith("claude-") for m in job["models"])
                saved = job.get("rows", []) if local else []
                if len(saved) > job.get("checkpoint_rows", 0):
                    job["restarts"] = 0  # limit consecutive restarts without progress
                job["checkpoint_rows"] = len(saved)
                job['restarts'] = job.get('restarts', 0) + 1
                if job['restarts'] <= 2:
                    job.update(status="queued", error=None, rows=saved)
                else:
                    job.update(status='failed', error='Interrupted by restart three times. Review partial results before retrying.')
        if (Path.home()/'factory/ledger.jsonl').is_file():
            os.environ.setdefault('SKILLS_FACTORY_LEDGER', str(Path.home()/'factory/ledger.jsonl'))
        if not self.file.exists():
            for path in sorted((HERE/'skills').glob('*/SKILL.md')):
                self.save(path.parent.name, path.read_text())
        self.commit()

    def commit(self):
        write(self.file, json.dumps(self.index))

    def state(self):
        with self.lock:
            state = copy.deepcopy(self.index)
        return dict(state, models=self.models, discoveries=discovery.discover(self.lab), benchmarked=benchmarked(self.lab))

    def save(self, name, text):
        name, text = slug(name), string(text)
        skills = self.index['skills']
        skill = next((s for s in skills if s['name'] == name), None)
        if not skill:
            skill = dict(name=name, versions=[])
            skills.insert(0, skill)
        key = identifier(text)
        versions = skill['versions']
        if not versions or versions[0]['id'] != key:
            versions[:] = [v for v in versions if v['id'] != key]
            versions.insert(0, dict(id=key, text=text, at=now()))
        return key

    def version(self, name, key):
        for skill in self.index['skills']:
            if skill['name'] == name:
                for v in skill['versions']:
                    if v['id'] == key:
                        return v['text']
        raise ValueError('Unknown skill revision')

    def freeze(self, name, cases, heldout):
        check(isinstance(cases, list) and 1 <= len(cases) <= 100, 'Choose 1–100 cases')
        prompts = set()
        for case in cases:
            string(case['name'], 150)
            string(case['kind'], 80)
            prompts.add(string(case['prompt'], 8000).strip().casefold())
            for key in ('required', 'forbidden'):
                check(type(case[key]) is list and len(case[key]) <= 50, 'Expected a list of checks')
                for phrase in case[key]:
                    string(phrase, 500)
            check(case['required'] or case['forbidden'], 'Each case needs a check')
        check(len({c['name'] for c in cases}) == len(prompts) == len(cases), 'Duplicate case or prompt')
        for s in self.index['suites']:
            if s['heldout'] != heldout:
                check(prompts.isdisjoint(c['prompt'].strip().casefold() for c in s['cases']),
                      'Keep held-out prompts separate from training prompts')
        key = identifier([name, cases, heldout])
        if not any(s['id'] == key for s in self.index['suites']):
            self.index['suites'].insert(0, dict(id=key, name=string(name, 120), cases=cases, heldout=heldout))
        return key

    def allowed(self, models):
        available = {m['name'] for m in self.models if m['available']}
        check(type(models) is list and models and len(set(models)) == len(models) and set(models) <= available,
              'Choose available models')
        return models

    def queue(self, a):
        models = self.allowed(a['models'])
        skill = a['skill']
        arms = {'none': ''}
        for key in a['versions']:
            arms[key] = self.version(skill, key)
        check(1 < len(arms) <= 9, 'Select 1–8 revisions')
        play = a['action'] == 'play'
        suite = None if play else next((s for s in self.index['suites'] if s['id'] == a['suite']), None)
        check(play or suite, 'Select a frozen suite')
        cases = suite['cases'] if suite else [dict(name='play', kind='play', prompt=string(a['prompt'], 8000),
                                                   required=[], forbidden=[])]
        repeats = 1 if play else number(a['repeats'], 1, 10)
        priority = a.get('priority', 'batch')
        check(priority in ('batch', 'factory'), 'Invalid priority')
        calls = len(arms)*len(cases)*repeats*len(models)
        check(calls <= 1000, 'Limit each experiment to 1000 calls')
        job = dict(id=secrets.token_hex(5), at=now(), status='queued', skill=skill, models=models, arms=arms,
                   suite=suite and suite['id'], heldout=bool(suite and suite['heldout']), cases=cases,
                   priority=priority, repeats=repeats, budget=number(a['budget'], calls, 2000000),
                   rows=[], summary=[], error='')
        self.index['jobs'].insert(0, job)
        return job['id']

    def release(self, a):
        skill, model, key = a['skill'], a['model'], a['version']
        text = self.version(skill, key)
        matches = [r for r in self.index['releases'] if (r['skill'], r['model'], r['version']) == (skill, model, key)]
        if a['action'] == 'rollback':
            check(matches, 'Only previously published revisions can be restored')
            proof = matches[0]['proof']
        else:
            proof = {}
            for j in self.index['jobs']:
                if j['skill'] != skill or j['status'] != 'done' or not j['suite'] or j['repeats'] < 2:
                    continue
                for m in j['summary']:
                    if m['model'] == model and m['arm'] == key:
                        proof.setdefault(str(j['heldout']), j['id'] if not m['errors'] and (m['diff'] or 0) > 0 else None)
            check(len(proof) == 2 and all(proof.values()) and a['job'] in proof.values(),
                  'Need a gain on both latest search and held-out jobs with at least two repeats each')
        dest = self.root/'published'/model/skill
        dest.mkdir(parents=True, exist_ok=True)
        write(dest/'SKILL.md', text)
        self.index['releases'].insert(0, dict(skill=skill, model=model, version=key, at=now(), proof=proof))

    def action(self, a):
        with self.lock:
            op = a['action']
            result = {}
            if op == 'save':
                result['id'] = self.save(a['name'], a['text'])
            elif op == 'generate':
                result['cases'] = discovery.generate(string(a['text']))
            elif op == 'freeze':
                result['id'] = self.freeze(a['name'], a['cases'], bool(a['heldout']))
            elif op in ('queue', 'play'):
                result['id'] = self.queue(a)
            elif op in ('release', 'rollback'):
                self.release(a)
            elif op == 'automate':
                if a['enabled']:
                    self.index.pop("scheduleError", None)
                    models = self.allowed(a['models'])
                    check(not any(m.startswith('claude-') for m in models), 'Automation uses local models only')
                    self.index.update(autoModels=models, autoBudget=number(a['budget'], 1000, 2000000))
                self.index['automation'] = bool(a['enabled'])
            else:
                raise ValueError('Unknown action')
            self.commit()
            return dict(ok=True, **result)

    def step(self, run):
        with self.lock:
            pending = [j for j in reversed(self.index['jobs']) if j['status'] == 'queued']
            if not pending:
                return False
            job = min(pending, key=lambda j: j['priority'] != 'factory')
            job['status'] = 'running'
            self.commit()

        def progress(row):
            with self.lock:
                from .trials import trial_key
                for i, existing in enumerate(job["rows"]):
                    if trial_key(existing) == trial_key(row):
                        job["rows"][i] = row
                        break
                else:
                    job["rows"].append(row)
                self.commit()

        try:
            result = run(dict(job), progress)
            with self.lock:
                job.update(result, status='done')
        except Exception as exc:
            with self.lock:
                job.update(status='failed', error=f'{type(exc).__name__} during execution')
        with self.lock:
            self.commit()
        return True

    def schedule(self, clock):
        """One bounded local campaign per Vilnius night, then periodic release rechecks."""
        with self.lock:
            idx = self.index
            day = clock.date().isoformat()
            if not idx['automation'] or clock.hour >= 8 or idx.get('scheduled') == day:
                return
            if any(j['status'] in ('queued', 'running') for j in idx['jobs']):
                return
            base = dict(action='queue', priority='batch', repeats=3, models=idx['autoModels'],
                        budget=idx['autoBudget']//2)
            for proposal in discovery.discover(self.lab):
                name = proposal['name']
                if name in idx['seen'] or any(s['name'] == name for s in idx['skills']):
                    continue
                conflict = any(c["prompt"].strip().casefold() == old["prompt"].strip().casefold()
                               for c in proposal["cases"] for suite in idx["suites"]
                               if suite["heldout"] != (c["kind"] in ("boundary", "adversarial"))
                               for old in suite["cases"])
                if conflict:
                    idx["scheduleError"] = "Skipped "+name+" because a prompt was reserved for another split."
                    idx["seen"].append(name)
                    self.commit()
                    continue
                text = proposal['text']
                versions = [self.save(name, t) for t in (text, *discovery.variants(text))]
                for held in (False, True):
                    cases = [c for c in proposal['cases'] if (c['kind'] in ('boundary', 'adversarial')) == held]
                    suite = self.freeze(name+(' validation' if held else ' search'), cases, held)
                    self.queue(dict(base, skill=name, versions=versions, suite=suite))
                idx['seen'].append(name)
                break
            else:
                current = {}
                for r in idx['releases']:
                    if r['model'] in base['models']:
                        current.setdefault((r['skill'], r['model']), r)
                if not current:
                    return
                r = list(current.values())[clock.date().toordinal() % len(current)]
                for job in list(idx['jobs']):
                    if job['id'] in r['proof'].values():
                        self.queue(dict(base, skill=r['skill'], versions=[r['version']],
                                        models=[r['model']], suite=job['suite']))
            idx['scheduled'] = day
            self.commit()

    def worker(self):
        from .trials import run
        while True:
            if self.step(run):
                continue
            try:
                self.schedule(datetime.now(ZoneInfo('Europe/Vilnius')))
            except Exception:
                with self.lock:
                    self.index = json.loads(self.file.read_text())
                    self.index["automation"] = False
                    self.index['scheduleError'] = 'Could not schedule discovery. Check draft cases and available models.'
                    self.commit()
            time.sleep(5)

    def harbor(self, trial=None):
        """Show verifier dimensions and tool sequence without exposing tool payloads or credentials."""
        result = []
        for path in sorted(self.lab.glob('runs/*/rows.jsonl'), reverse=True):
            for row in discovery._rows(path):
                name = row.get('trial')
                if not isinstance(name, str) or not re.fullmatch(r'[\w.-]+', name) or name in ('.', '..'):
                    continue
                key = identifier([path.parent.name, name])
                if trial is None:
                    result.append(dict(id=key, cell=path.parent.name, trial=name, score=row.get('score')))
                elif key == trial:
                    files = (path.parent/'jobs').glob('**/'+name+'/agent/trajectory.json')
                    file = next(files, None)
                    steps = json.loads(file.read_text()).get('steps', []) if file else []
                    return dict(dims=row.get('dims'), error=row.get('exception'), turns=row.get('turns'),
                                tools=row.get('tool_calls'), timeline=[
                                    dict(step=s.get('step_id'), at=s.get('timestamp'),
                                         tools=[c.get('function_name') for c in s.get('tool_calls') or []])
                                    for s in steps if s.get('source') == 'agent'])
        return result


def benchmarked(lab):
    """The pinned and upstream skill sets the lab runs as agent benchmark arms (arms.json entries from ops/skills, and
    versions found upstream under LAB/variants), with their source, size and newest result: Studio shows them beside
    its own single-prompt library, linking to their benchmark pages."""
    import sys
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    try:
        import lab as lab_mod
        import skillpage
    except ImportError:
        return []
    arms = json.loads((HERE / 'arms.json').read_text()).get('arms', {})
    names = [a for a, dirs in arms.items() if dirs and all(str(d).startswith('skills/') for d in dirs)]
    names += sorted(p.name for p in (Path(lab) / 'variants').glob('*~*') if p.is_dir())
    rows = []
    for cell_json in sorted((Path(lab) / 'runs').glob('*/cell.json')):
        rows.append((json.loads(cell_json.read_text()).get('arm'), cell_json.parent))
    out = []
    for arm in names:
        info = skillpage.lineage(arm, lab) or {}
        dirs = skillpage.skill_dirs(arm, lab, [])
        words = sum(d.get('words', 0) for d in skillpage.describe(dirs))
        verdicts = []
        for name, d in rows:
            if name != arm or '-screen-' in d.name:
                continue
            experiment = d.name.rsplit(f'-{arm}', 1)[0]
            # a running cell has no rows.jsonl yet (2026-12-15: Studio failed to load while sflo-open's cell ran)
            mine = lab_mod._read_rows([p for p in [d / 'rows.jsonl'] if p.exists()])
            base = lab_mod._read_rows([p for p in [d.parent / f'{experiment}-none' / 'rows.jsonl'] if p.exists()])
            if mine and base:
                verdicts.append({'experiment': experiment, 'verdict': lab_mod.compare(mine + base, arm)['verdict'], 'runs': len(mine)})
        out.append({'arm': arm, 'skills': len(dirs), 'words': words, 'source': info.get('url'),
                    'commit': (info.get('this_commit') or '')[:7], 'newest': (info.get('head') or '')[:7],
                    'latest_version': info.get('latest'), 'results': verdicts})
    return out
