"""Hidden checks of the Markdown TOC task: runs /workspace/mdtoc.mjs on prepared files."""
import json, os, subprocess, tempfile

TOOL = '/workspace/mdtoc.mjs'
results, current = {}, None


def group(name):
    global current
    current = name
    results.setdefault(name, [0, 0])


def check(label, fn):
    r = results[current]
    r[1] += 1
    try:
        fn()
        r[0] += 1
        print('PASS', current, '-', label)
    except Exception as e:  # noqa: BLE001 - every failure is a failed check
        print('FAIL', current, '-', label, '-', repr(e)[:400])


def _eq(a, b):
    assert a == b, f'{a!r} != {b!r}'


def tmp(text):
    with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False, encoding='utf-8') as f:
        f.write(text)
    return f.name


def run(path, *args):
    return subprocess.run(['node', TOOL, path, *args], capture_output=True, text=True, timeout=60)


def toc(text, *args):
    p = run(tmp(text), *args)
    _eq(p.returncode, 0)
    return p.stdout.rstrip('\n').split('\n') if p.stdout.strip() else []


DOC = '''# Project

Intro.

## Install

### From source

#### Deep detail

## Usage & options
'''

group('basics')
check('levels 2 and 3 with indents, title and level 4 left out', lambda: _eq(toc(DOC), [
    '- [Install](#install)', '  - [From source](#from-source)', '- [Usage & options](#usage--options)']))
check('--max-depth 4 includes level 4', lambda: _eq(toc(DOC, '--max-depth', '4')[2], '    - [Deep detail](#deep-detail)'))
check('--max-depth 2', lambda: _eq(toc(DOC, '--max-depth', '2'), ['- [Install](#install)', '- [Usage & options](#usage--options)']))
check('closing hashes and leading spaces', lambda: _eq(toc('## Title ##\n   ## Spaced\n    ## code indent\n##NoSpace\n'), [
    '- [Title](#title)', '- [Spaced](#spaced)']))

group('anchors')
check('punctuation removed, spaces become hyphens', lambda: _eq(toc("## What's new? (v2.0)\n## A/B -- test\n"), [
    "- [What's new? (v2.0)](#whats-new-v20)", '- [A/B -- test](#ab----test)']))
check('letters of other languages stay', lambda: _eq(toc('## Ąžuolas ir Žalgiris\n## Привет мир\n'), [
    '- [Ąžuolas ir Žalgiris](#ąžuolas-ir-žalgiris)', '- [Привет мир](#привет-мир)']))
check('duplicates get -1, -2, counting every heading', lambda: _eq(toc('# Setup\n## Setup\n## Setup\n#### Setup\n## Setup\n'), [
    '- [Setup](#setup-1)', '- [Setup](#setup-2)', '- [Setup](#setup-4)']))
check('a duplicate of a numbered anchor', lambda: _eq(toc('## A 1\n## A\n## A\n'), ['- [A 1](#a-1)', '- [A](#a)', '- [A](#a-2)']))

group('markup')
check('inline markup is removed from text and anchor', lambda: _eq(toc('## The `run()` call\n## See [docs](http://x.org/a)\n## **Bold** and _em_\n'), [
    '- [The run() call](#the-run-call)', '- [See docs](#see-docs)', '- [Bold and em](#bold-and-em)']))
check('headings in fenced code are ignored', lambda: _eq(toc('## Real\n```bash\n## not a heading\n~~~\n## still code\n```\n~~~\n## also code\n~~~\n## Last\n'), [
    '- [Real](#real)', '- [Last](#last)']))
check('a code fence does not end on the other fence kind', lambda: _eq(toc('~~~\n```\n## inside\n~~~\n## after\n'), ['- [after](#after)']))

group('write')


def _write():
    p = tmp('# T\n\n<!-- toc -->\nold line\n<!-- tocstop -->\n\n## One\n### Two\n')
    r = run(p, '--write')
    _eq(r.returncode, 0); _eq(r.stdout, '')
    want = '# T\n\n<!-- toc -->\n- [One](#one)\n  - [Two](#two)\n<!-- tocstop -->\n\n## One\n### Two\n'
    _eq(open(p, encoding='utf-8').read(), want)
    run(p, '--write')
    _eq(open(p, encoding='utf-8').read(), want)


def _nomarkers():
    _eq(run(tmp('## A\n')).returncode, 0)  # the tool works, so exit 1 is its own
    text = '## One\n'
    p = tmp(text)
    r = run(p, '--write')
    _eq(r.returncode, 1); assert r.stderr.strip(); _eq('    at ' in r.stderr, False)
    _eq(open(p, encoding='utf-8').read(), text)


check('replaces the table between the markers, twice gives the same file', _write)
check('without markers: exit 1, file unchanged', _nomarkers)

group('errors')


def _code(args, code, path=None):
    _eq(run(tmp('## A\n'), '--max-depth', '3').returncode, 0)  # the tool works, so the codes below are its own
    r = run(path or tmp('## A\n'), *args)
    _eq(r.returncode, code); assert r.stderr.strip(); _eq('    at ' in r.stderr, False)


check('missing file: exit 1', lambda: _code([], 1, '/nonexistent/a.md'))
check('--max-depth 7: exit 2', lambda: _code(['--max-depth', '7'], 2))
check('--max-depth x: exit 2', lambda: _code(['--max-depth', 'x'], 2))
check('unknown option: exit 2', lambda: _code(['--frobnicate'], 2))

reward = {k: round(v[0] / v[1], 4) if v[1] else 0 for k, v in results.items()}
os.makedirs('/logs/verifier', exist_ok=True)
with open('/logs/verifier/reward.json', 'w') as f:
    json.dump(reward, f)
print(json.dumps(reward))
