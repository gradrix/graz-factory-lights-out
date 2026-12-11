"""Is a model served fast enough to answer a long review before the benchmark's request timeout? (unit 25)

    serve_probe.py speed OUT MODEL [MODEL ...]       one long made-up prompt per model; OUT gets the usable models
    serve_probe.py verdicts ITEMS OUT MODEL [...]    why QA verdicts come back malformed: answer sizes per request setting

speed: a tier B model (experts in RAM) can load, answer a short preflight and still read a 50K-token review at 80 tokens/s,
so that every request times out after hours of GPU (gpt-oss-120b, 2026-12-10). The gate takes llama.cpp's own timings
for a long prompt, scales them to the largest QA request (PROMPT tokens in, the review's max_tokens out) and keeps a
model only if that stays under half the request timeout. Kept models are taken fastest first while the sum over a whole
QA suite stays within BUDGET_H. A model that errors or reports no timings is not usable.

verdicts: for the first items of the QA suite, the factory reviewer's request under each of ARMS; writes sizes and the
finish reason only (no item text), so a truncated answer, an endless thought and bad JSON can be told apart.
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gflo import gpu_turn  # noqa: E402

PROMPT, ANSWER, TIMEOUT_S = 52000, 4096, 900  # largest screen QA prompt; review.py max_tokens; rolebench qa_row timeout
ITEMS, BUDGET_H = 70, 14
ENDPOINT = 'http://127.0.0.1:18000/v1/chat/completions'
KEY = Path.home() / '.local/state/gflo-router/api-key'


def request_s(timings):
    """Seconds for the largest review at the measured speeds; None without usable timings."""
    read, write = (timings or {}).get('prompt_per_second'), (timings or {}).get('predicted_per_second')
    if not read or not write:
        return None
    return PROMPT / read + ANSWER / write


def choose(seconds):
    """(kept models fastest first, {left out: reason}) from {model: seconds per request, None for unmeasured}."""
    kept, out, total = [], {}, 0.0
    for model, value in sorted(seconds.items(), key=lambda kv: (kv[1] is None, kv[1] or 0, kv[0])):
        if value is None:
            out[model] = 'not measured'
        elif value > TIMEOUT_S / 2:
            out[model] = f'{value:.0f} s per review, over {TIMEOUT_S // 2}'
        elif (total + value * ITEMS) / 3600 > BUDGET_H:
            out[model] = f'over the {BUDGET_H} h budget ({value * ITEMS / 3600:.1f} h more)'
        else:
            kept.append(model)
            total += value * ITEMS
    return kept, out


def ask(body, timeout=TIMEOUT_S):
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + KEY.read_text().strip()})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def speed(out, models, ask=ask):
    filler = '\n'.join(f'entry {k}: value {k * 7919 % 10007}' for k in range(2800))  # about 30-40K tokens, no task data
    seconds = {}
    for model in models:
        try:
            gpu_turn.safe_point()  # before the load and the timed answer, never inside them (unit 28c)
            ask({'model': model, 'messages': [{'role': 'user', 'content': 'Reply with OK.'}], 'max_tokens': 8})  # load
            answer = ask({'model': model, 'max_tokens': 256, 'temperature': 0, 'cache_prompt': False, 'messages': [
                {'role': 'user', 'content': filler + '\nDescribe the entries above in detail.'}]})
            timings = answer.get('timings')
            seconds[model] = request_s(timings)
            print(f"{model}: {(timings or {}).get('prompt_n')} tokens read at {(timings or {}).get('prompt_per_second')}/s, "
                  f"written at {(timings or {}).get('predicted_per_second')}/s", flush=True)
        except Exception as error:
            seconds[model] = None
            print(f'{model}: {type(error).__name__}: {str(error)[:200]}', flush=True)
    kept, left = choose(seconds)
    Path(out).write_text(' '.join(kept) + '\n')
    for model, reason in left.items():
        print(f'left out {model}: {reason}')
    print('usable: ' + ' '.join(f'{m} ({seconds[m]:.0f} s)' for m in kept))
    return kept


ARMS = {'as-is': {}, 'schema': {'schema': True}, 'low': {'reasoning_effort': 'low'}, 'room': {'max_tokens': 16384}}


def arm_body(body, change, schema):
    body = {**body, **{k: v for k, v in change.items() if k != 'schema'}}
    if change.get('schema'):
        body['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'answer', 'strict': True, 'schema': schema}}
    return body


def sizes(answer):
    choice = answer['choices'][0]
    content = choice['message'].get('content') or ''
    try:
        valid = isinstance(json.loads(content), dict)
    except ValueError:
        valid = False
    return {'finish': choice.get('finish_reason'), 'tokens': (answer.get('usage') or {}).get('completion_tokens'),
            'thought_chars': len(choice['message'].get('reasoning_content') or ''), 'answer_chars': len(content),
            'json': valid}


def pick(items, count):
    """COUNT item ids spread over the suite, half correct patches and half defective ones."""
    names = []
    for label in ('correct', 'defective'):
        group = sorted(i for i, item in items.items() if item['label'] == label)
        names += group[::max(1, len(group) // (count // 2))][:count // 2]
    return names


def verdicts(items_dir, out, models, count=8):
    from gflo.review import SYSTEM, complete, review_schema
    import qa_items
    import rolebench
    items = dict(qa_items.load(Path(items_dir)))
    names = pick(items, count)
    failed = 0

    class Capture:
        """Stands in for the factory's client, so the request is the reviewer's own."""
        def __init__(self, model):
            self.config, self.body = {'model': model, 'review_reasoning': 'medium'}, None

        def observe(self, *args, **kwargs):
            pass

        def request(self, path, body, timeout=None):
            self.body = body
            return {'choices': [{'message': {'content': '{}'}}]}

    with open(out, 'a') as handle:
        for model in models:
            for arm, change in ARMS.items():
                rows = []
                for name in names:
                    item = items[name]
                    client = Capture(model)
                    complete(client, SYSTEM + rolebench.QA_SCOPE, json.dumps({k: item[k] for k in ('objective', 'patch', 'files')}), 'qa')
                    gpu_turn.safe_point()  # outside the timed request (unit 28c)
                    started = time.time()
                    try:
                        row = sizes(ask(arm_body(client.body, change, review_schema(item['files']))))
                    except Exception as error:
                        row, failed = {'error': type(error).__name__}, failed + 1
                    rows.append(dict(row, model=model, arm=arm, id=name, label=item['label'], seconds=round(time.time() - started, 1)))
                    handle.write(json.dumps(rows[-1]) + '\n')
                    handle.flush()
                print(f"{model} {arm}: json {sum(r.get('json', False) for r in rows)}/{len(rows)}, cut at the limit "
                      f"{sum(r.get('finish') == 'length' for r in rows)}, no answer text {sum(r.get('answer_chars') == 0 for r in rows)}, "
                      f"errors {sum('error' in r for r in rows)}", flush=True)
    return failed


if __name__ == '__main__':
    if len(sys.argv) > 3 and sys.argv[1] == 'speed':
        sys.exit(0 if speed(sys.argv[2], sys.argv[3:]) else 1)
    if len(sys.argv) > 4 and sys.argv[1] == 'verdicts':
        sys.exit(1 if verdicts(sys.argv[2], sys.argv[3], sys.argv[4:]) else 0)
    sys.exit(__doc__)
