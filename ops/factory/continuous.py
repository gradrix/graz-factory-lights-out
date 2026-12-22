"""One paired offline implementation trial per tick. No publication or workspace access."""
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import uuid

from gflo import gpu_turn
from gflo.pi_atom import AtomWorker
from gflo.worker import skill_prompt

ROOT = Path.home() / '.local/state/gflo-continuous'
CODE = Path(__file__).resolve().parents[2]
MODEL = 'qwen4-35b'
SKILLS = ('build-verify', 'lite-sflo-dev', 'lite-matt-tdd')
CASES = {
    'eviction': ('Simulate an initially empty LRU cache holding at most n distinct integers. Return the miss count. Hits refresh recency. Capacity zero always misses.',
                 'cache=[]; misses=0\n    for x in xs:\n        if x in cache: cache.remove(x)\n        else: misses+=1\n        cache.append(x)\n        if len(cache)>n: cache.pop(0)\n    return misses'),
    'batches': ('Pack values in order into contiguous nonempty batches with sum of absolute values at most n. Greedily take the longest fitting prefix. An oversized item always runs alone. Return batches of original integers.',
                'out=[]\n    for x in xs:\n        if not out or sum(map(abs,out[-1]))+abs(x)>n: out.append([])\n        out[-1].append(x)\n    return out'),
    'cooldown': ('Return accepted indices in order. Accept an item unless the same value was accepted in the preceding n indices of the original input. Rejections never extend the cooldown.',
                 'last={}; out=[]\n    for i,x in enumerate(xs):\n        if x not in last or i-last[x]>n: out.append(i); last[x]=i\n    return out'),
    'quantiles': ('Return the lower median of every contiguous length n window in original window order. For n=0 or n exceeding the input length return [].',
                  'return [sorted(xs[i:i+n])[(n-1)//2] for i in range(len(xs)-n+1)] if n else []'),
    'windows': ('Return every contiguous length n slice, in order. Nonpositive n gives [].',
                'return [xs[i:i+n] for i in range(len(xs)-n+1)] if n>0 else []'),
    'runs': ('Return [value,count] pairs for consecutive equal runs of length at least n, preserving order.',
             'from itertools import groupby\n    return [[x,k] for x,g in groupby(xs) if (k:=len(list(g)))>=n]'),
    'peaks': ('Return indices strictly greater in value than every other item within n positions, clipping at both ends. Include isolated indices.',
              'return [i for i,x in enumerate(xs) if all(i==j or abs(i-j)>n or x>y for j,y in enumerate(xs))]'),
    'pairs': ('Return the count of index pairs i < j with abs(xs[i]-xs[j]) exactly n. Count duplicates by index.',
              'return sum(abs(x-y)==n for i,x in enumerate(xs) for y in xs[i+1:])'),
    'spans': ('Return the longest contiguous length whose sum is at most n, or zero. Negative numbers are allowed.',
              'return max([0]+[j-i for i in range(len(xs)) for j in range(i+1,len(xs)+1) if sum(xs[i:j])<=n])'),
    'recent': ('Keep the last n occurrences of each value in original order. Zero n gives [].',
               'return [x for i,x in enumerate(xs) if xs[i+1:].count(x)<n]'),
}
SEED = 'def solve(xs, n):\n    return None\n'
DRIVER = """
import json,sys
source,inputs=json.load(sys.stdin)
scope={}
exec(source,scope)
results=[]
for xs,n in inputs:
    before=xs[:]
    result=scope['solve'](xs,n)
    results.append([result,xs==before])
print(json.dumps(results,separators=(',',':')))
"""


def plan(index):
    # Three balanced repeats per case per block. Rotate skill only at block boundaries.
    block, offset = divmod(index, 6 * len(CASES))
    repeat, case = divmod(offset // 2, len(CASES))
    lane = 'skills' if offset % 2 else 'factory'
    arm = SKILLS[block % len(SKILLS)] if lane == 'skills' else 'context'
    return dict(index=index, block=block, lane=lane, case=list(CASES)[case], repeat=repeat,
                arms=[arm, 'base'] if (case + repeat + block) % 2 else ['base', arm])


def examples(case, block):
    rng = random.Random(f'{case}-{block}')
    return [([],0), ([1],0), ([1,1,1],1), ([0,-1,2,-1],2), ([2,2,2],8)] + [
        ([rng.randint(-4,4) for _ in range(rng.randrange(18))], rng.randrange(9)) for _ in range(60)]


def execute(image, source, inputs):
    # Pass inputs only. Expected results never enter the candidate's container.
    name = 'gflo-check-' + uuid.uuid4().hex
    cmd = ['docker','run','--rm','--name',name,'--network','none','--read-only','--cap-drop=ALL',
           '--security-opt=no-new-privileges','--user','65534:65534','--memory=128m','--cpus=1',
           '--pids-limit=16','--log-driver=none','-i',image]
    try:
        # Truncate output inside the container before sending it to the controller.
        cmd += ['sh','-c','timeout 6 python -IB -c "$1" 2>/dev/null | head -c 65537','sh',DRIVER]
        r = subprocess.run(cmd, input=json.dumps([source,inputs]).encode(), capture_output=True, timeout=16)
    except subprocess.TimeoutExpired:
        subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=10)
        raise
    if r.returncode:
        raise RuntimeError('container unavailable')
    return r.stdout.strip()


class Checks:
    def __init__(self, image, case, block):
        self.image = image
        self.inputs = examples(case, block)
        source = 'def solve(xs, n):\n    ' + CASES[case][1] + '\n'
        scope = {}
        exec(source, scope)  # fixed, reviewed reference only
        self.expected = [[scope['solve'](xs,n),True] for xs,n in self.inputs]
        if not self.check(source, True) or self.check(SEED, True):
            raise RuntimeError('oracle control failed')

    def check(self, source, hidden):
        count = len(self.inputs) if hidden else 5
        expected = json.dumps(self.expected[:count],separators=(',',':')).encode()
        return execute(self.image, source, self.inputs[:count]) == expected

    def cleanup(self, workspace):
        pass

    def verify(self, root, task, out):
        return dict(passed=self.check((root/'app.py').read_text(), False), checks='public examples only')


def trial(spec, arm, checks):
    config = dict(endpoint='http://127.0.0.1:18000',api_key_file=str(Path.home()/'.local/state/gflo-router/api-key'),
                  worker='scoped', model=MODEL, reasoning='high', use_server_context=True, thinking_budget=1024,
                  atom_context=arm=='context')
    if arm in SKILLS:
        config['skill_file'] = str(CODE/'ops/skilllab/skills'/arm)
    task = dict(atom=dict(id='solve',files=['app.py'],test_path='examples.json'),checks=[],max_turns=8,
                objective='Implement solve(xs, n) in app.py with Python 3.12 standard library only. '
                'xs is a list of integers, n a nonnegative integer. Never mutate xs. '+CASES[spec['case']][0]+
                ' Public examples.json contains input and expected output pairs.')
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/'workspace'
        root.mkdir()
        (root/'app.py').write_text(SEED)
        (root/'examples.json').write_text(json.dumps(list(zip(checks.inputs[:5],[x[0] for x in checks.expected[:5]]))))
        start, paused = time.monotonic(), gpu_turn.paused()
        result = AtomWorker(config,checks)(root,task,None,1)
        source = (root/'app.py').read_text()
        passed = checks.check(source,True)
        events = [json.loads(line) for line in (root.parent/'attempts/1/trajectory.jsonl').read_text().splitlines()]
        actual = next(e['skill_sha256'] for e in events if e['event']=='scope')
        if actual != hashlib.sha256(skill_prompt(config).encode()).hexdigest():
            raise ValueError('prompt mismatch')
        return dict(arm=arm, passed=passed, turns=result['turns'], prompt_digest=actual,
                    checks=sum(e.get('call',{}).get('name')=='check' for e in events),
                    tokens=sum(e['body']['usage']['total_tokens'] for e in events if e['event']=='response'),
                    seconds=round(time.monotonic()-start-(gpu_turn.paused()-paused),3),
                    patch=hashlib.sha256(source.encode()).hexdigest())


def write(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def summary(rows):
    lanes = {}
    for lane in ('factory','skills'):
        group = [r for r in rows if r['lane']==lane]
        if group:
            group = [r for r in group if r['block']==group[-1]['block'] and r['identity']==group[-1]['identity']]
        pairs = [r for r in group if r['state']=='complete']
        arms = {}
        for pair in pairs:
            for row in pair['rows']:
                totals = arms.setdefault(row['arm'], Counter())
                totals.update(attempts=1,verified=int(row['passed']),seconds=row['seconds'],tokens=row['tokens'])
        lanes[lane] = dict(pairs=len(pairs),invalid=len(group)-len(pairs),arms=arms)
    return lanes


def update(root, phase, **fields):
    write(root/'status.json',dict(phase=phase,at=int(time.time()),**fields))


def tick(root, identity):
    results = root/'receipts'
    results.mkdir(exist_ok=True)
    paths = sorted(results.glob('*.json'))
    previous = [json.loads(p.read_text()) for p in paths[-60:]]
    index = len(paths)
    if previous and previous[-1]['index'] != index-1:
        raise ValueError('receipt sequence changed')
    spec = plan(index)
    pending = root/'pending.json'
    row = json.loads(pending.read_text()) if pending.exists() else dict(**spec,identity=identity,rows=[],errors=[])
    if row['identity'] != identity or any(row[k]!=v for k,v in spec.items()):
        raise ValueError('trial identity mismatch')
    update(root, 'controls', **spec)
    if row.pop('inflight', False):
        row['errors'].append('Interrupted')
    row['inflight'] = True
    write(pending, row)
    try:
        if len(row['errors']) >= 3:
            raise InterruptedError('Repeatedly interrupted')
        checks = Checks(identity['image'],spec['case'],spec['block'])
        for arm in spec['arms'][len(row['rows']):]:
            gpu_turn.safe_point(strict=True)
            update(root, 'running', arm=arm, **spec)
            row['rows'].append(trial(spec, arm, checks))
            write(pending,row)
        row['state']='complete'
    except Exception as exc:
        if len(row['errors']) < 3:
            row['errors'].append(type(exc).__name__)
        row.pop('inflight', None)
        write(pending,row)
        if len(row['errors']) < 3:
            update(root,'retry',reason=type(exc).__name__,**spec)
            return
        row['state']='invalid'
    row.pop('inflight', None)
    row['at']=int(time.time())
    write(pending,row)
    pending.replace(results/f'{index:09d}.json')
    recent=(previous+[row])[-60:]
    write(root/'summary.json',dict(at=row['at'],completed=index+1,lanes=summary(recent),
        latest=[{k:r[k] for k in ('index','lane','case','state','rows','at','errors')} for r in recent[-8:]]))
    update(root, 'scheduled', **plan(index+1))


def main():
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    if sys.argv[1:] == ['worker']:
        if not os.environ.get('GPU_LEASE_ID'):
            raise RuntimeError('GPU lease required')
        tick(ROOT,json.loads((CODE/'identity.json').read_text()))
        return
    with (ROOT/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (ROOT/'STOP').exists():
            update(ROOT,'paused')
            return
        update(ROOT,'waiting')
        result=subprocess.run(['gpu-lease','run','--class','batch','--name','gflo-continuous','--kind','llm',
                               '--wait-max','60','--',sys.executable,'-B','-m','ops.factory.continuous','worker'])
        if result.returncode:
            update(ROOT,'deferred' if result.returncode==75 else 'blocked',code=result.returncode)
            sys.exit(result.returncode)


if __name__ == '__main__':
    main()
