"""Small paired Pi study on noncoding tasks. No scripts run on the controller."""
import argparse
import json
from pathlib import Path
import random
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from gflo import gpu_turn, scratchpad
from gflo.pi_atom import pi
from gflo.worker import ModelWorker

ARMS = (('inline','high'), ('inline_python','high'), ('file_python','high'),
        ('file_python','low'), ('file_python','xhigh'))


def cases(seed):
    rng = random.Random(seed)
    values = [rng.randrange(10,980) for _ in range(40)]
    data = 'id,reading\n'+''.join(f'{i},{v}\n' for i,v in enumerate(values))
    yield 'sum',data,'Return the sum of readings above 500 where id is even.',sum(v for i,v in enumerate(values) if i%2==0 and v>500)
    rows = [(rng.randrange(12),rng.choice(['ok','error'])) for _ in range(55)]
    data = 'job,status\n'+''.join(f'{i},{status}\n' for i,status in rows)
    yield 'events',data,'Count distinct jobs whose last status in row order is error.',list(dict(rows).values()).count('error')
    data = 'code,city\n27,Tallinn\n14,Vilnius\n83,Helsinki\n37,Riga\n'
    yield 'lookup',data,'Return the code for Vilnius.',14


def measure(config, arm, case, seed):
    key, data, question, target = case
    schema = [] if arm=='inline' else [scratchpad.SCHEMA]
    prompt = question+' Reply with a single integer only.'
    if schema:
        prompt += ' Python can read data.csv in the current directory.'
    if arm!='file_python':
        prompt += '\nCSV:\n'+data
    messages = [dict(role='system',content='You are a data analyst. Check your answer.'),
                dict(role='user',content=prompt)]
    client = ModelWorker(dict(config,sampling=dict(config['sampling'],seed=seed)),None)
    agent = pi(messages, lambda event:None, schema)
    start, paused = time.monotonic(), gpu_turn.paused()
    value = None
    row = dict(arm=arm,effort=config['reasoning'],case=key,seed=seed,passed=False,tools=0,calls=0,prompt=0,generated=0)
    try:
        for _ in range(12):
            event = agent.send(value)
            if event['op']=='done':
                row['passed'] = (messages[-1].get('content') or '').strip()==str(target)
                break
            if event['op']=='tool':
                if not schema or event['name']!='python':
                    raise ValueError('tool not available')
                row['tools'] += 1
                value = scratchpad.execute(event['args'],{'data.csv':data})
                continue
            messages.extend(event['results'])
            body = client.chat_body(messages,schema)
            if not schema:
                body.pop('tools')
                body.pop('tool_choice')
            client.fit_context(body)
            response = client.request('/v1/chat/completions',body,timeout=600)
            usage = response['usage']
            row['calls'] += 1
            row['prompt'] += usage['prompt_tokens']
            row['generated'] += usage['completion_tokens']
            choice = response['choices'][0]
            if choice['finish_reason']=='length':
                row['error']='length'
                break
            value = {k:v for k,v in choice['message'].items()
                     if k in ('role','content','tool_calls','reasoning','reasoning_content')}
            messages.append(value)
        else:
            row['error']='step limit'
    finally:
        agent.close()
    return dict(row,seconds=round(time.monotonic()-start-(gpu_turn.paused()-paused),2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config',type=Path)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    base = json.loads(args.config.read_text())
    config = dict(model='qwen4-35b',reasoning='low',thinking_budget=None,use_server_context=True,
                  sampling=dict(temperature=1,top_p=.95,top_k=20),endpoint=base['endpoint'],
                  api_key_file=base['api_key_file'])
    if args.out.exists():
        parser.error('Choose a fresh output file')
    for seed in range(2):
        for i,case in enumerate(cases(seed)):
            order = ARMS[i:]+ARMS[:i]
            for arm,effort in (reversed(order) if seed else order):
                row = measure(dict(config,reasoning=effort),arm,case,seed)
                with args.out.open('a') as f:
                    f.write(json.dumps(row)+'\n')
                print(row,flush=True)


if __name__=='__main__':
    main()
