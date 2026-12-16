"""Paired, alternating local coder replays. Run as python -m ops.factory.skillbench under a GPU lease."""
import argparse
import json
from pathlib import Path

from ops.factory import replay
from ops.skilllab import evidence


def benchmark(out, coder, skill, repeats=3, run_queue=None, split="search"):
    out, skill = Path(out).resolve(), Path(skill).resolve()
    config = json.loads(Path(coder).read_text())
    config.setdefault('worker', 'pi')
    evidence.local_only(config)
    if config.get('public_docs'):
        raise ValueError('Live references are incompatible with frozen skill comparisons')
    config.pop('skill_file', None)
    config.pop('skill_evidence', None)
    if not (skill/'SKILL.md').is_file() or config['model'].startswith('codex:'):
        raise ValueError('Expected a local coder and a skill directory')
    config.setdefault('sampling', {})
    atoms = json.loads((out/'atoms.json').read_text())
    keys = [a['key'] for a in atoms]
    if split not in ("search","confirm") or any("chain" in a and len(a["chain"]) < 2 for a in atoms):
        raise ValueError("Invalid split or chain")
    if repeats < 2 or not keys or len(keys) != len(set(keys)):
        raise ValueError('Need distinct atoms and repeated trials')
    revision = evidence.digest([evidence.tree(skill)])
    root = Path(__file__).resolve().parents[2]
    protocol = evidence.digest([config, atoms, repeats, evidence.tree(root/'gflo'),
                                evidence.tree(root/'ops/factory')])
    from ops.factory.selection import profile
    identity = dict(split=split, profile=profile(config), cases=[evidence.digest(a.get('chain',a.get('atom'))) for a in atoms],
                    harness=config.get('worker','gflo'), chains=sum('chain' in a for a in atoms), role='coder', model=config['model'], skill=skill.name, revision=revision,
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
    timings = {}
    signals = {"unmet":set(), "retries":set()}
    cases = dict(zip(keys, identity["cases"]))
    for seed in range(repeats):
        for arm in ('none', 'skill'):
            path = out/f'pair-{seed}-{arm}'/'results.jsonl'
            records = [json.loads(line) for line in path.read_text().splitlines()]
            if sorted(r['key'] for r in records) != sorted(keys):
                raise ValueError('Incomplete replay')
            for r in records:
                counts = timings.setdefault(arm, dict(minutes=0, first_pass=0, retries=0, integrated=0))
                counts["minutes"] = round(counts["minutes"] + r["minutes"], 2)
                counts["first_pass"] += int(r["status"] == "accepted" and r["attempts"] == r["steps"])
                counts["retries"] += max(0, (r["attempts"] or 0) - min(r["steps"], r["integrated"] + 1))
                counts["integrated"] += r.get("integrated") or 0
                ok = r['status'] == 'accepted'
                if arm == "none" and r["status"] == "exhausted":
                    signals["unmet"].add(cases[r["key"]])
                elif arm == "none" and ok and (r["attempts"] or 0) > r["steps"]:
                    signals["retries"].add(cases[r["key"]])
                measured = r.get('usage_complete') and r['prompt_tokens'] and r['completion_tokens']
                rows.append(dict(task=r['key'], arm=arm, passed=ok, score=int(ok), skill_opened=False,
                                 reward_valid=r['status'] in ('accepted','exhausted'),
                                 tokens_in=r['prompt_tokens'] if measured else None,
                                 tokens_out=r['completion_tokens'] if measured else None))
    if evidence.digest([evidence.tree(skill)]) != revision or json.loads((out/'atoms.json').read_text()) != atoms:
        raise ValueError('Inputs changed')
    report = dict(identity, execution=timings, **evidence.assess(rows, 'skill', repeats))
    if split == "search":
        report["signals"] = {key:sorted(values) for key,values in signals.items()}
    evidence.publish(out, report)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out')
    parser.add_argument('coder')
    parser.add_argument('skill')
    parser.add_argument("--split", choices=["search","confirm"], default="search")
    parser.add_argument('--repeats', type=int, default=3)
    print(json.dumps(benchmark(**vars(parser.parse_args())), indent=2))
