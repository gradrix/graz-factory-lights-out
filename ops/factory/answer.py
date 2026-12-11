"""Answer a factory question issue (issue loop v1): read the issue thread, research with tools, print the reply.

  answer.py ISSUE_JSON --config CONFIG [--snapshot LABEL=DIR ...] [--web]

ISSUE_JSON holds {"repo", "number", "title", "body", "comments": [{"user", "body"}]}. Runs on the rig with the model
router. The research loop and its tools are the researcher role's (ops/benchmark/research.py, measured by rolebench).
Two exclusive tool sets (decision 005: the role that sees the lab never gets the web, so lab details cannot reach a
search engine): by default read-only repository tools over the given snapshots; with --web only search and fetch
through the research zone. Prints one JSON object: {"answer", "calls", "forced", "mode", "seconds"}.
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'benchmark'))
sys.path.insert(0, str(HERE.parents[1]))

import modes  # noqa: E402
import research  # noqa: E402
from gflo.worker import ModelWorker  # noqa: E402

REGISTRY = HERE.parents[1] / 'ops' / 'models' / 'registry.json'
MAX_CALLS = 30
LAB = """You are the GFLO factory's researcher, answering a question the owner filed as an issue in their home lab's
Forgejo. Use the tools to find evidence in the repository snapshots (read-only: list, read, grep); do not guess.
Snapshots: {snapshots}. A snapshot named lab-now, when present, is a live read-only view of the lab taken just now
(services up or down, alerts, host load, the GPU rig, open issues and pull requests): use it for questions about the
current state, the other snapshots for how things are configured. When you know the answer, call answer once with the full reply to post in the issue thread:
Markdown, direct answer first, then the evidence as file paths with line numbers. Say plainly what you could not
find or verify. Never quote secrets, keys, passwords or tokens, even if a file contains them."""
WEB = """You are the GFLO factory's researcher, answering a question the owner filed as an issue. Use the web tools
(search, fetch) to find primary sources; do not guess. When you know the answer, call answer once with the full
reply to post in the issue thread: Markdown, direct answer first, then the sources as URLs. Say plainly what you could
not find or verify."""


def thread(issue):
    parts = [f"Issue {issue['repo']}#{issue['number']}: {issue['title']}\n\n{issue.get('body') or '(no description)'}"]
    parts += [f"Comment by {c['user']}:\n{c['body']}" for c in issue.get('comments', [])]
    return '\n\n---\n\n'.join(parts) + '\n\n---\n\nAnswer the latest question in this thread.'


def specs_for(names):
    return [t for t in research.TOOLS if t['function']['name'] in names]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('issue')
    parser.add_argument('--config', required=True)
    parser.add_argument('--snapshot', action='append', default=[], help='LABEL=DIR')
    parser.add_argument('--web', action='store_true')
    args = parser.parse_args()
    issue = json.loads(Path(args.issue).read_text())
    # the researcher slot (unit 26a): roles.researcher if set, else model, at its registry reasoning level
    config = modes.role_config(json.loads(Path(args.config).read_text()), json.loads(REGISTRY.read_text()), 'researcher')
    snapshots = dict(s.split('=', 1) for s in args.snapshot)
    if args.web:
        tools, system, specs = research.Tools({}), WEB, specs_for({'search', 'fetch', 'answer'})
    else:
        if not snapshots:
            parser.error('lab mode needs at least one --snapshot')
        tools = research.Tools(snapshots, web=lambda *a, **k: 'web tools are not available here')
        system, specs = LAB.format(snapshots=', '.join(snapshots)), specs_for({'list', 'read', 'grep', 'answer'})
    item = {'question': thread(issue)}
    start = time.time()
    result = research.ask(ModelWorker(config, None), config, item, _NoSnapshotsSuffix(tools), max_calls=MAX_CALLS,
                          system=system, specs=specs, final_turn=True)
    print(json.dumps({'answer': result.get('answer'), 'calls': result.get('calls'), 'forced': bool(result.get('forced')),
                      'mode': 'web' if args.web else 'lab', 'seconds': round(time.time() - start)}))


class _NoSnapshotsSuffix:
    """research.ask appends the snapshot names to the question; the system prompt already names them."""

    def __init__(self, tools):
        self._tools = tools
        self.snapshots = {}

    def __getattr__(self, name):
        return getattr(self._tools, name)


if __name__ == '__main__':
    main()
