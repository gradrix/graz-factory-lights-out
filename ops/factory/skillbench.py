"""Paired, alternating local coder replays. Run as python -m ops.factory.skillbench under a GPU lease."""
import argparse
import json
from pathlib import Path

from ops.factory import replay
from ops.skilllab import evidence


def benchmark(out, coder, skill, repeats=3, run_queue=None):
    out, skill = Path(out).resolve(), Path(skill).resolve()
    config = json.loads(Path(coder).read_text())
    evidence.local_only(config)
    config.pop('skill_file', None)
    if not (skill/'SKILL.md').is_file() or config['model'].startswith('codex:'):
        raise ValueError('Expected a local coder and a skill directory')
    config.setdefault('sampling', {})
    atoms = json.loads((out/'atoms.json').read_text())
    keys = [a['key'] for a in atoms]
    if repeats < 2 or not keys or len(keys) != len(set(keys)):
        raise ValueError('Need distinct atoms and repeated trials')
    revision = evidence.digest([evidence.tree(skill)])
    root = Path(__file__).resolve().parents[2]
    protocol = evidence.digest([config, atoms, repeats, evidence.tree(root/'gflo'),
                                evidence.tree(root/'ops/factory')])
    identity = dict(role='coder', model=config['model'], skill=skill.name, revision=revision,
                    protocol=protocol, repeats=repeats, tasks=len(keys))
    manifest = out/'pair.json'
    if not manifest.exists() and list(out.glob('pair-*')):
        raise ValueError('Unbound previous runs')
    evidence.freeze(manifest, identity)
    for arm in ('none', 'skill'):
        evidence.freeze(out/f'{arm}.json', config if arm == 'none' else dict(config, skill_file=str(skill)))
    for seed in range(repeats):
        for i in range(len(keys)):
            order = ('none', 'skill') if (seed+i)%2 == 0 else ('skill', 'none')
            for arm in order:
                if evidence.digest([evidence.tree(skill)]) != revision:
                    raise ValueError('Skill changed')
                replay.run(out, f'pair-{seed}-{arm}', out/f'{arm}.json', seed=seed, only=i, run_queue=run_queue,
                           environment_store=str(Path.home()/'gflo-bench'/'envs'))
    rows = []
    for seed in range(repeats):
        for arm in ('none', 'skill'):
            path = out/f'pair-{seed}-{arm}'/'results.jsonl'
            records = [json.loads(line) for line in path.read_text().splitlines()]
            if sorted(r['key'] for r in records) != sorted(keys):
                raise ValueError('Incomplete replay')
            for r in records:
                ok = r['status'] == 'accepted'
                measured = r.get('usage_complete') and r['prompt_tokens'] and r['completion_tokens']
                rows.append(dict(task=r['key'], arm=arm, passed=ok, score=int(ok), skill_opened=False,
                                 reward_valid=r['status'] in ('accepted','exhausted'),
                                 tokens_in=r['prompt_tokens'] if measured else None,
                                 tokens_out=r['completion_tokens'] if measured else None))
    if evidence.digest([evidence.tree(skill)]) != revision or json.loads((out/'atoms.json').read_text()) != atoms:
        raise ValueError('Inputs changed')
    report = dict(identity, **evidence.assess(rows, 'skill', repeats))
    evidence.publish(out, report)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out')
    parser.add_argument('coder')
    parser.add_argument('skill')
    parser.add_argument('--repeats', type=int, default=3)
    print(json.dumps(benchmark(**vars(parser.parse_args())), indent=2))
