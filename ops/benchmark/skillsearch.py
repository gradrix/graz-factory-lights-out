"""Micro-skill search for a role (unit 20): which short instructions, together, make this model better at the role?

  skillsearch.py split   ITEMS OUT
  skillsearch.py greedy  ITEMS OUT --config CONFIG --library ops/skills/micro/qa
  skillsearch.py gepa    ITEMS OUT --config CONFIG [--budget 600]
  skillsearch.py final   ITEMS OUT --config CONFIG [--arm NAME=FILE ...]

QA role first. Items (ops/benchmark/qa_items.py) are split by task, once, into a search set and a held-out set
(OUT/split.json); the search never sees the held-out set. Score = balanced accuracy (correct patches accepted and
defects caught weigh equally). greedy: start from no skill, add the micro-skill whose paired gain over the current set
is most certain (bootstrap over items), stop when none is certain enough. gepa: GEPA (gepa-ai/gepa) evolves the greedy
result's text with reflections by the same local model on failed items. final: every arm on the held-out set, paired
against no skill. Every review is cached in OUT/cache.jsonl by (text, item), so reruns and arms share work.
Run in the gflo-gepa image (ops/benchmark/images/gepa.Dockerfile) with the router reachable.
"""
import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
import qa_items  # noqa: E402
import rolebench  # noqa: E402

HEADER = '\n\nROLE PRACTICES (follow each one in this review):\n'
CERTAIN = 0.9  # bootstrap probability that a gain is real before a micro-skill is kept


def task_of(item_id):
    return item_id.split('/')[0]


def split(items, share=0.6, seed='unit20'):
    """Search and held-out item ids, by task (a task's reference and mutants stay together), stable across runs."""
    search, held = [], []
    for item_id, _ in items:
        bucket = int(hashlib.sha256(f'{seed}:{task_of(item_id)}'.encode()).hexdigest(), 16) % 1000
        (search if bucket < share * 1000 else held).append(item_id)
    return search, held


def weights(items, ids):
    """Per-item weight so that the mean of weighted hits is balanced accuracy."""
    labels = {i: item['label'] for i, item in items if i in ids}
    count = {label: sum(v == label for v in labels.values()) for label in set(labels.values())}
    return {i: len(ids) / (len(count) * count[label]) for i, label in labels.items()}


def hit(row):
    return float(row.get('scored') and not row.get('malformed') and
                 row['decision'] == ('pass' if row['label'] == 'correct' else 'repair'))


def compose(parts):
    return HEADER + '\n'.join(f'- {p.strip()}' for p in parts) if parts else ''


def micro(path):
    """A micro-skill's instruction text, without its source comment."""
    return '\n'.join(line for line in Path(path).read_text().splitlines() if not line.startswith('<!--')).strip()


class Reviews:
    """Cached QA reviews: (skill text, item id) -> row."""

    def __init__(self, out, items, review):
        self.path, self.items, self.review = Path(out) / 'cache.jsonl', dict(items), review
        self.rows = {}
        if self.path.exists():
            for row in map(json.loads, self.path.read_text().splitlines()):
                if row.get('scored'):
                    self.rows[(row['text_sha'], row['id'])] = row

    def get(self, text, ids):
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
        found = {}
        for item_id in ids:
            row = self.rows.get((sha, item_id))
            if row is None:
                row = dict(self.review(text, item_id, self.items[item_id]), text_sha=sha)
                with self.path.open('a') as stream:
                    stream.write(json.dumps(row) + '\n')
                if row.get('scored'):
                    self.rows[(sha, item_id)] = row
            found[item_id] = row
        return found


def score(rows, w):
    return sum(w[i] * hit(r) for i, r in rows.items()) / len(rows)


def gain_certainty(new, old, w, draws=2000, seed=0):
    """Mean paired gain of NEW over OLD and the share of bootstrap resamples (over items) where it is positive."""
    ids = sorted(new)
    diffs = [w[i] * (hit(new[i]) - hit(old[i])) for i in ids]
    rng = random.Random(seed)
    positive = 0
    for _ in range(draws):
        sample = [diffs[rng.randrange(len(diffs))] for _ in ids]
        positive += sum(sample) > 0
    return sum(diffs) / len(ids), positive / draws


def greedy(reviews, ids, w, library, log=print):
    chosen, current = [], reviews.get('', ids)
    log(json.dumps({'step': 'start', 'score': round(score(current, w), 3)}))
    while True:
        best = None
        for name, text in library.items():
            if name in [n for n, _ in chosen]:
                continue
            rows = reviews.get(compose([t for _, t in chosen] + [text]), ids)
            gain, certain = gain_certainty(rows, current, w)
            log(json.dumps({'step': 'try', 'with': [n for n, _ in chosen] + [name], 'score': round(score(rows, w), 3),
                            'gain': round(gain, 3), 'certain': certain}))
            if gain > 0 and certain >= CERTAIN and (best is None or (certain, gain) > best[0]):
                best = ((certain, gain), name, text, rows)
        if best is None:
            break
        chosen.append((best[1], best[2]))
        current = best[3]
        log(json.dumps({'step': 'keep', 'set': [n for n, _ in chosen], 'score': round(score(current, w), 3)}))
    for name, text in list(chosen):  # drop-one ablation: a member that no longer earns its place leaves
        rest = [t for n, t in chosen if n != name]
        rows = reviews.get(compose(rest), ids)
        if score(rows, w) >= score(current, w):
            chosen = [(n, t) for n, t in chosen if n != name]
            current = rows
            log(json.dumps({'step': 'drop', 'name': name, 'score': round(score(current, w), 3)}))
    return [n for n, _ in chosen], compose([t for _, t in chosen])


class Adapter:
    """GEPA adapter: the candidate's one component is the practices text appended to the reviewer's prompt."""

    propose_new_texts = None  # GEPA's own reflective proposal (instruction_proposal.py), with REFLECT as its language model

    def __init__(self, reviews, w):
        self.reviews, self.w = reviews, w

    def evaluate(self, batch, candidate, capture_traces=False):
        from gepa.core.adapter import EvaluationBatch
        rows = self.reviews.get(candidate['practices'], [i for i, _ in batch])
        scores = [self.w[i] * hit(rows[i]) for i, _ in batch]
        return EvaluationBatch(outputs=[rows[i] for i, _ in batch], scores=scores,
                               trajectories=[(item, rows[i]) for i, item in batch] if capture_traces else None)

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        records = []
        for item, row in eval_batch.trajectories:
            right = hit(row)
            expected = 'pass (the change is correct)' if item['label'] == 'correct' else 'repair (the change has a planted defect)'
            records.append({'Inputs': {'objective': item['objective'][:1500], 'patch': item['patch'][:3000]},
                            'Generated Outputs': json.dumps(row.get('verdict') or {'error': row.get('reason') or row.get('error')})[:2500],
                            'Feedback': ('Right verdict.' if right else f'Wrong verdict: the right decision is {expected}.') +
                                        (f" The defect is at {item['mutation']['path']} line {item['mutation']['line']}."
                                         if item.get('mutation') and not right else '')})
        return {name: records for name in components_to_update}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=['split', 'greedy', 'gepa', 'final'])
    parser.add_argument('items')
    parser.add_argument('out')
    parser.add_argument('--config')
    parser.add_argument('--library')
    parser.add_argument('--budget', type=int, default=600)
    parser.add_argument('--arm', action='append', default=[], help='NAME=FILE: practices text or a whole skill dir')
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    items = qa_items.load(args.items)
    split_file = out / 'split.json'
    if not split_file.exists():
        search, held = split(items)
        split_file.write_text(json.dumps({'search': search, 'held_out': held}, indent=1) + '\n')
    ids = json.loads(split_file.read_text())
    if args.mode == 'split':
        return print({k: len(v) for k, v in ids.items()})
    config = json.loads(Path(args.config).read_text())
    client = rolebench.ModelWorker(config, None)
    reviews = Reviews(out, items, lambda text, item_id, item: rolebench.qa_row(client, config, item_id, item, skill=text))
    log_path = out / f'{args.mode}.log'

    def log(line):
        print(line, flush=True)
        with log_path.open('a') as stream:
            stream.write(line + '\n')

    if args.mode == 'greedy':
        library = {p.stem: micro(p) for p in sorted(Path(args.library).glob('*.md'))}
        w = weights(items, set(ids['search']))
        names, text = greedy(reviews, ids['search'], w, library, log)
        (out / 'greedy.json').write_text(json.dumps({'chosen': names, 'text': text}, indent=1) + '\n')
    elif args.mode == 'gepa':
        import gepa
        w = weights(items, set(ids['search']))
        seed = json.loads((out / 'greedy.json').read_text())['text'] or HEADER + '- Review carefully.'
        data = [(i, dict(items)[i]) for i in ids['search']]

        def reflect(prompt):
            body = {'model': config['model'], 'messages': [{'role': 'user', 'content': prompt}], 'temperature': 0.7,
                    'max_tokens': 8192, 'reasoning_effort': config.get('reasoning', 'medium'),
                    'chat_template_kwargs': {'enable_thinking': True}}
            return client.request('/v1/chat/completions', body, timeout=1800)['choices'][0]['message']['content']

        result = gepa.optimize(seed_candidate={'practices': seed}, trainset=data, valset=data, adapter=Adapter(reviews, w),
                               reflection_lm=reflect, max_metric_calls=args.budget, run_dir=str(out / 'gepa'), seed=0)
        best = result.best_candidate['practices']
        (out / 'gepa.json').write_text(json.dumps({'text': best}, indent=1) + '\n')
        log(json.dumps({'step': 'gepa_best', 'chars': len(best)}))
    else:
        w = weights(items, set(ids['held_out']))
        arms = {'none': ''}
        for name, path in (a.split('=', 1) for a in args.arm):
            path = Path(path)
            if path.suffix == '.json':
                arms[name] = json.loads(path.read_text())['text']
            else:
                arms[name] = rolebench.skill_prompt({'skill_file': str(path)})
        base = reviews.get('', ids['held_out'])
        report = {}
        for name, text in arms.items():
            rows = reviews.get(text, ids['held_out'])
            gain, certain = gain_certainty(rows, base, w)
            report[name] = {'held_out_score': round(score(rows, w), 3), 'gain_vs_none': round(gain, 3), 'certain': certain,
                            **{k: v for k, v in rolebench.qa_summary(list(rows.values())).items() if k != 'median_s'}}
            log(json.dumps({'arm': name, **report[name]}))
        (out / 'final.json').write_text(json.dumps(report, indent=1) + '\n')


if __name__ == '__main__':
    main()
