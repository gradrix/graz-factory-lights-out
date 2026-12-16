"""Replay fixed source inclusion questions against gflo HEAD. Run with PYTHONPATH=. from root."""
import json
import subprocess
import time

from gflo.code_graph import snapshot

QUESTIONS = [
    ('Inspect rollback of an unhealthy image during app shipping', 'ops/apps/ship.py'),
    ('Find where Forgejo change requests are turned into pull requests', 'ops/factory/request.py'),
    ('How are dependency manifests frozen for a prepared environment', 'gflo/environment.py'),
    ('Where does the explorer inspect live pages and propose improvements', 'ops/factory/explore.py'),
    ('Trace how the change queue applies a patch to its integration branch', 'gflo/queue.py'),
    ('Change how a named reference is fetched from the public documentation catalog', 'gflo/public_docs.py'),
    ('Where does an independent reviewer reject a patch', 'gflo/review.py'),
    ('Find where an acceptance test checks for new failures against the baseline', 'gflo/recipes/suite_acceptance.py'),
    ('How do we choose local or hosted models per role?', 'ops/factory/modes.py'),
    ('Where is a project checkpoint restored between milestones?', 'ops/factory/project_run.py'),
    ('Find the HTTP relay that waits for GPU access before forwarding inference requests', 'ops/gpu/relay.py'),
    ('Which module invokes the isolated Pi bridge and dispatches file edits?', 'gflo/pi_atom.py'),
    ('Where do we run a disposable offline Python experiment with copies of source files?', 'gflo/scratchpad.py'),
    ('Which layer validates the independent test evidence before release?', 'ops/factory/team.py'),
    ('Where does the scheduler stop and restart the text generation engine during media work?', 'ops/gpu/vllm_guard.py'),
    ('Which module assembles the current app inventory on the control desk?', 'ops/factory/flow.py'),
]


def main():
    old = set()
    remaining = 120000
    tree = subprocess.check_output(['git', 'ls-tree', '-rl', 'HEAD'], text=True)
    for line in tree.splitlines():
        meta, name = line.split('\t', 1)
        mode, kind, _, size = meta.split()
        if name.startswith('.') or kind != 'blob' or mode not in ('100644', '100755'):
            continue
        if not (name.endswith('.py') or name in ('README.md', 'deploy.json', 'pyproject.toml')):
            continue
        if int(size) <= remaining and len(old) < 80:
            old.add(name)
            remaining -= int(size)
    for query, target in QUESTIONS:
        start = time.monotonic()
        files, _, graph = snapshot('.', query)
        print(json.dumps(dict(indexed=graph['indexed'], target=target, baseline=target in old,
                              ranked=target in files, seconds=round(time.monotonic()-start, 3))), flush=True)


if __name__ == '__main__':
    main()
