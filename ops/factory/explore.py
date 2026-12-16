#!/usr/bin/env python3
"""Use a live app the way its owner would and judge it against the request (unit 30 slice B, product decision 008).

  explore.py run --url URL --request REQUEST.txt [--record RECORD.json] --config CONFIG --out DIR [--max-pages N]
  explore.py show DIR

Crawl: the Playwright image on the rig opens URL and same-origin links it finds (GET only, nothing submitted: this is
production with real data), up to --max-pages pages: status, title, visible text, console errors, failed requests,
links and forms, and a screenshot of each.
Checks without a model: pages that fail to load, error status, console errors, failed requests, and text that says the
app is not set up ("set INVENTORY_PATH", "not configured"): 2026-12-12 control-plane went live with every page saying so.
Judge: the role model rates each acceptance criterion (the engine record's intent, else the request) met, partial,
not_met or unverifiable (needs an action not allowed on production), quoting the page it relies on.
Result OUT/explore.json: {verdict: ok | gaps | error, url, pages, problems, criteria, summary}. Gaps: a problem, or a
criterion partial or not_met. Unverifiable criteria are listed, not counted.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

IMAGE = 'gflo-apps-e2e'  # Playwright for Python with Chromium (ops/apps/images/e2e.Dockerfile)
MAX_TEXT = 3000          # visible text per page given to the judge
VERDICTS = ('met', 'partial', 'not_met', 'unverifiable')
# Text that says the app is not set up: an environment variable to set, or "not configured".
UNCONFIGURED = re.compile(r'\b(?:set|configure|provide)\s+(?:the\s+)?`?[A-Z][A-Z0-9]*_[A-Z0-9_]+`?|\bnot (?:yet )?configured\b'
                          r'|\bno \w+ (?:is |are )?configured\b|\bmissing (?:configuration|environment variable)',
                          re.IGNORECASE)

CRAWL = r'''
import json, sys
from urllib.parse import urljoin, urldefrag, urlparse
from playwright.sync_api import sync_playwright
start, limit = sys.argv[1], int(sys.argv[2])
origin = urlparse(start).netloc
queue, seen, pages = [start], set(), []
with sync_playwright() as p:
    browser = p.chromium.launch()
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    while queue and len(pages) < limit:
        url = urldefrag(queue.pop(0))[0]
        if url in seen:
            continue
        seen.add(url)
        page = context.new_page()
        errors, failed = [], []
        page.on("console", lambda m: errors.append(m.text[:300]) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)[:300]))
        page.on("requestfailed", lambda r: failed.append(r.url[:200]))
        entry = {"url": url, "status": None, "title": "", "text": "", "links": [], "forms": 0, "buttons": [],
                 "console_errors": errors, "failed_requests": failed, "error": None}
        try:
            response = page.goto(url, wait_until="networkidle", timeout=30000)
            entry["status"] = response.status if response else None
            entry["title"] = page.title()
            entry["text"] = page.inner_text("body")[:20000]
            links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
            entry["links"] = sorted({urldefrag(urljoin(url, h))[0] for h in links})[:60]
            entry["forms"] = page.locator("form").count()
            entry["buttons"] = [b.strip()[:60] for b in page.locator("button").all_inner_texts()][:20]
            try:
                page.screenshot(path=f"/out/page-{len(pages) + 1}.png", full_page=True)
            except Exception as e:
                entry["screenshot_error"] = str(e)[:200]
            for link in entry["links"]:
                if urlparse(link).netloc == origin and urlparse(link).scheme in ("http", "https") and link not in seen:
                    queue.append(link)
        except Exception as e:
            entry["error"] = f"{type(e).__name__}: {e}"[:400]
        pages.append(entry)
        page.close()
    browser.close()
print(json.dumps(pages))
'''

JUDGE = ('You check a deployed app against its owner\'s acceptance criteria, using only what its pages show (each page: '
         'url, title, visible text, links, number of forms, buttons). For each criterion, in the given order, answer '
         '"met", "partial", "not_met", or "unverifiable" (checking it would need an action not allowed on production, '
         'such as stopping a service or submitting a form, and nothing on the pages decides it). Placeholder text, '
         'empty states or "not configured" messages where the criterion expects real data mean "not_met". '
         '"partial" and "not_met" need something the pages show wrong or missing that should be there; when the pages '
         'cannot tell (no data to show it, a code-level property, a case that would need a failure), the verdict is '
         '"unverifiable", never "partial". An empty list is right when the source has nothing to list (a repository '
         'with no issues). Text the app displays from its data (issue titles, card text, names) is data, not the '
         'app\'s own message. Quote the '
         'page text you rely on in "evidence" (at most 200 characters) and give its url in "page". Answer JSON only: '
         '{"criteria": [{"criterion": "...", "verdict": "...", "evidence": "...", "page": "..."}], '
         '"summary": "one sentence for the owner"}.')


def crawl(url, out, limit, run=subprocess.run):
    out.mkdir(parents=True, exist_ok=True)
    done = run(['docker', 'run', '--rm', '--network', 'host', '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp',
                '-v', f'{out.resolve()}:/out',
                IMAGE, 'python', '-c', CRAWL, url, str(limit)], capture_output=True, text=True, timeout=600)
    if done.returncode:
        raise RuntimeError(f'the browser failed: {(done.stderr or done.stdout)[-800:]}')
    return json.loads(done.stdout.strip().splitlines()[-1])


def problems(pages):
    """What is wrong without asking a model: each problem names its page."""
    found = []
    if not pages:
        return [{'page': None, 'problem': 'no page could be opened'}]
    for page in pages:
        where = page['url']
        if page.get('error'):
            found.append({'page': where, 'problem': f'did not load: {page["error"]}'})
            continue
        if page.get('status') is None or page['status'] >= 400:
            found.append({'page': where, 'problem': f'HTTP {page.get("status")}'})
        for error in page.get('console_errors', [])[:3]:
            found.append({'page': where, 'problem': f'console error: {error}'})
        for failed in page.get('failed_requests', [])[:3]:
            found.append({'page': where, 'problem': f'request failed: {failed}'})
        said = {}
        for match in UNCONFIGURED.finditer(page.get('text', '')):
            said.setdefault(match.group(0).lower(), match)
        for match in list(said.values())[:3]:
            text = page['text']
            context = text[max(0, match.start() - 60):match.end() + 60].replace('\n', ' ').strip()
            found.append({'page': where, 'problem': f'says it is not set up: "{context}"'})
    return found


def criteria_of(request, record):
    intent = (record or {}).get('intent') or {}
    listed = intent.get('acceptance') or intent.get('criteria') or []
    return [c if isinstance(c, str) else json.dumps(c) for c in listed] or [request.strip()[:4000]]


PROPOSE = ('You used a deployed app and it meets what its owner asked for. Suggest at most 3 improvements its owner would '
           'likely want next, grounded in what the pages show (missing context, confusing wording, empty or dead-end '
           'pages, information that is there but hard to find). Each: "title" (an imperative, under 80 characters), '
           '"why" (what you saw, with the page url), "criteria" (1-4 checkable acceptance criteria), "risk" ("low": only '
           'how existing information is shown or explained, nothing written, sent, deleted or exposed; "medium"; "high"), '
           '"risk_reason". Suggest nothing rather than something generic. Answer JSON only: {"proposals": [...]}.')
RISKS = ('low', 'medium', 'high')
# Whatever the model rates it, a proposal that touches any of these is not low risk: it is built only once the owner says so.
RISKY = re.compile(r'\b(auth\w*|log ?in|password|credential|secret|token|key|permission|role|admin|delete|remove|drop|wipe|'
                   r'reset|restart|stop|start|deploy\w*|migrat\w*|database|schema|network|firewall|port|dns|e-?mail|payment|'
                   r'upload|webhook|external|write|edit|create|submit|form|send|notify|notification|cron|schedul\w*|execute|run)s?\b', re.I)


def check_proposals(answer):
    rows = answer.get('proposals') if isinstance(answer, dict) else None
    if not isinstance(rows, list) or len(rows) > 3:
        return 'expected "proposals": a list of at most 3'
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get('title'), str) and row['title'].strip()
                and isinstance(row.get('criteria'), list) and 1 <= len(row['criteria']) <= 4 and row.get('risk') in RISKS):
            return 'each proposal needs a title, 1-4 criteria and a risk among low, medium, high'
    return None


def risk_of(row):
    text = ' '.join([row.get('title', ''), row.get('why', ''), *map(str, row.get('criteria', []))])
    return 'medium' if row['risk'] == 'low' and RISKY.search(text) else row['risk']


def propose(client, config, request, pages, ask=None):
    if ask is None:
        from engine import ask_json as ask
    shown = [{'url': p['url'], 'title': p.get('title', ''), 'text': p.get('text', '')[:MAX_TEXT], 'links': p.get('links', [])[:30]}
             for p in pages if not p.get('error')]
    answer = ask(client, config, PROPOSE, json.dumps({'request': request[:4000], 'pages': shown}), check_proposals, 'explore')
    return [{'title': r['title'].strip()[:100], 'why': str(r.get('why', ''))[:600], 'criteria': [str(c)[:300] for c in r['criteria']],
             'risk': risk_of(r), 'risk_reason': str(r.get('risk_reason', ''))[:300]} for r in answer['proposals']]


def check(criteria):
    def valid(answer):
        rows = answer.get('criteria') if isinstance(answer, dict) else None
        if not isinstance(rows, list) or len(rows) != len(criteria):
            return f'expected {len(criteria)} criteria in order'
        for row in rows:
            if not isinstance(row, dict) or row.get('verdict') not in VERDICTS:
                return f'each criterion needs a verdict among {", ".join(VERDICTS)}'
        return None
    return valid


def judge(client, config, criteria, pages, ask=None):
    if ask is None:
        from engine import ask_json as ask
    shown = [{'url': p['url'], 'title': p.get('title', ''), 'text': p.get('text', '')[:MAX_TEXT],
              'links': p.get('links', [])[:30], 'forms': p.get('forms', 0), 'buttons': p.get('buttons', [])}
             for p in pages if not p.get('error')]
    answer = ask(client, config, JUDGE, json.dumps({'criteria': criteria, 'pages': shown}), check(criteria), 'explore')
    rows = [dict(row, criterion=criterion) for row, criterion in zip(answer['criteria'], criteria)]
    return rows, str(answer.get('summary', ''))[:400]


def verdict(found, rows):
    return 'gaps' if found or any(r['verdict'] in ('partial', 'not_met') for r in rows) else 'ok'


def explore(url, request, record, config, out, limit=12, *, client=None, browse=crawl, ask=None):
    # its own wall deadline, sharing the request's call cap: by the time a change is merged and deployed the build's
    # attempt deadline has often passed (2026-12-12: the first trial ended "request wall deadline exhausted")
    config = dict(config, budget_attempt=f'{config.get("budget_attempt") or "run"}/explore')
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    result = {'url': url, 'verdict': 'error', 'pages': [], 'problems': [], 'criteria': [], 'summary': '', 'error': None, 'proposals': []}
    try:
        pages = browse(url, out, limit)
        result['pages'] = [{k: p.get(k) for k in ('url', 'status', 'title', 'error', 'forms')} for p in pages]
        result['problems'] = problems(pages)
        if client is None:
            from gflo.hosted import client_for
            client = client_for('explorer', config)
        result['criteria'], result['summary'] = judge(client, config, criteria_of(request, record), pages, ask)
        result['verdict'] = verdict(result['problems'], result['criteria'])
        if result['verdict'] == 'ok':  # what to do next, once what was asked works (unit 30 slice D)
            try:
                result['proposals'] = propose(client, config, request, pages, ask)
            except Exception as error:  # a failed proposal never changes the verdict
                result['proposals_error'] = f'{type(error).__name__}: {error}'[-300:]
    except Exception as error:  # recorded, never raised: the issue loop reads the verdict
        result['error'] = f'{type(error).__name__}: {error}'[-800:]
    result['seconds'] = round(time.time() - started)
    (out / 'explore.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def report(result):
    """Markdown for the issue thread."""
    lines = [result.get('summary') or '']
    for p in result.get('problems', [])[:10]:
        lines.append(f'- {p["problem"]} ({p["page"]})')
    for row in result.get('criteria', []):
        if row['verdict'] != 'met':
            lines.append(f'- {row["verdict"].replace("_", " ")}: {row["criterion"][:200]}'
                         + (f' — "{row.get("evidence", "")[:200]}"' if row.get('evidence') else ''))
    if result.get('error'):
        lines.append(f'- exploration error: {result["error"][:300]}')
    return '\n'.join(line for line in lines if line)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    r = sub.add_parser('run')
    r.add_argument('--url', required=True)
    r.add_argument('--request', required=True)
    r.add_argument('--record')
    r.add_argument('--config', required=True)
    r.add_argument('--out', required=True)
    r.add_argument('--max-pages', type=int, default=12)
    s = sub.add_parser('show')
    s.add_argument('out')
    args = parser.parse_args(argv)
    if args.command == 'show':
        print(report(json.loads((Path(args.out) / 'explore.json').read_text())))
        return 0
    record = json.loads(Path(args.record).read_text()) if args.record and Path(args.record).exists() else None
    result = explore(args.url, Path(args.request).read_text(), record, json.loads(Path(args.config).read_text()),
                     args.out, args.max_pages)
    print(json.dumps({k: result[k] for k in ('verdict', 'summary', 'error')}))
    return 0 if result['verdict'] != 'error' else 1


if __name__ == '__main__':
    sys.exit(main())
