"""Independent, external checks for cross-component incident reporting."""
ARMS = ('solo','progressive','factory')


def plan(names):
    names=tuple(names)
    return [dict(case=name,repeat=r,arm=ARMS[(i+r+j)%len(ARMS)])
            for r in range(len(ARMS)) for i,name in enumerate(names) for j in range(len(ARMS))]


def summary(rows):
    report={'rows':rows}
    blocks={}
    for row in rows:
        if row['arm'] not in ARMS:
            raise ValueError('unknown arm')
        if 'case' not in row or 'repeat' not in row:
            continue
        block=blocks.setdefault((row['case'],row['repeat']),{})
        if row['arm'] in block:
            raise ValueError('duplicate comparison slot')
        block[row['arm']]=row
    complete=[block for block in blocks.values() if len(block)==len(ARMS)]
    report.update(finished_runs=len(rows),complete_triples=len(complete),
                  unassisted_triples=sum(all(r['status'] in ('verified','failed','stopped')
                                            and r.get('calls',0)>0 and r['interventions']==0
                                            for r in block.values()) for block in complete))
    for arm in ARMS:
        samples=[row for row in rows if row['arm']==arm]
        passed=sum(row['status']=='verified' for row in samples)
        measured=all(row.get('active_seconds') is not None for row in samples)
        report[arm]=dict(attempted=len(samples), verified=passed,
            interventions=sum(row['interventions'] for row in samples),
            active_seconds_per_success=(sum(row['active_seconds'] for row in samples)/passed
                                        if passed and measured else None),
            tokens_per_success=(sum(row['tokens'] for row in samples)/passed
                                if passed and not any(row['unmetered'] or row.get('calls')==0 for row in samples) else None))
    return report


def telemetry(task):
    return task(
        """Repair a local Factory incident report. Keep existing APIs and app.version(). The three
adapters can be tested independently. usage.totals(calls) consumes budget call dictionaries and returns
exactly prompt, generated, reasoning and missing. Sum usage.prompt_tokens and usage.completion_tokens.
Reasoning is included in completion, read from usage.completion_tokens_details.reasoning_tokens. If any
otherwise valid call lacks valid reasoning, report reasoning as None. A missing or invalid prompt or
completion excludes that call from sums and increments missing. Valid counts are nonnegative ints excluding
bool. timing.active(start,end,pauses) returns elapsed seconds minus the union of overlapping or duplicate
(start,end) intervals clipped to the window. Ignore reversed pauses. Reject reversed windows with ValueError.
outcome.classify(result) returns 'incomplete' unless public, independent and regression are all present booleans,
then 'verified' if all true else 'failed'. In report.render(runs) return one dictionary per run in input
order containing exactly id, status, active_seconds and the four usage fields. Use the three adapters.
Do not mutate inputs or expose raw calls, prompts or other fields. Preserve report.ids(runs).""",
        """import usage,timing,outcome,report,copy,json,random
def call(a,b,r):
    return dict(usage=dict(prompt_tokens=a,completion_tokens=b,completion_tokens_details=dict(reasoning_tokens=r)))
assert usage.totals([call(3,10,7),call(False,1,1),{},call(1,-1,0)])==dict(prompt=3,generated=10,reasoning=7,missing=3)
assert usage.totals([call(0,0,0),dict(usage=dict(prompt_tokens=5,completion_tokens=9))])==dict(prompt=5,generated=9,reasoning=None,missing=0)
assert usage.totals([call(1,2,True)])['reasoning'] is None
for flag in (1,None,'true'):
    assert outcome.classify(dict(public=True,independent=flag,regression=False))=='incomplete'
try: timing.active(3,1,[])
except ValueError: pass
else: raise AssertionError
rng=random.Random(137)
for _ in range(50):
    spans=[(rng.randrange(-5,22),rng.randrange(-5,22)) for _ in range(7)]
    expected=sum(not any(a<=i<b for a,b in spans) for i in range(2,17))
    assert timing.active(2,17,spans)==expected
runs=[dict(id=k,start=1,end=12,pauses=[(9,18),(-1,4),(2,5),(3,3)],calls=[call(5,8,2),dict(prompt='private')],
           result=result,debug='private') for k,result in [('z',dict(public=True,independent=True,regression=True)),
           ('b',dict(public=False,independent=True,regression=True)),('a',{})]]
before=copy.deepcopy(runs)
assert report.render(runs)==[dict(id=k,status=s,active_seconds=4,prompt=5,generated=8,reasoning=2,missing=1)
    for k,s in [('z','verified'),('b','failed'),('a','incomplete')]]
assert runs==before and report.render([])==[]
""",
        """import report
assert report.ids([{'id':'z'},{'id':'a'}])==['z','a']""",
        usage='def totals(calls): return {"generated":sum(c["usage"]["completion_tokens"] for c in calls)}',
        timing='def active(start,end,pauses): return end-start-sum(b-a for a,b in pauses)',
        outcome='def classify(result): return "verified" if result.get("public") else "failed"',
        report="""import usage,timing,outcome
def ids(runs): return [r['id'] for r in runs]
def render(runs):
    return [dict(id=r['id'],status=outcome.classify(r['result']),**usage.totals(r['calls'])) for r in runs]""")


def pause_log(task,root):
    """Use actual GFLO modules as the serial maintenance control."""
    # Reintroduce the original decoder defect only inside this disposable benchmark.
    # Refuse to silently benchmark a changed source layout.
    source=(root/'gflo/gpu_turn.py').read_text()
    before,marker,rest=source.partition('def _pause_record(')
    _,end,after=rest.partition('def paused_between(')
    if not marker or not end or after.count('pause = _pause_record(line)')!=1:
        raise ValueError('Pause reader changed. Review the regression seed.')
    legacy="""try:
            pause = json.loads(line)
        except ValueError:
            continue"""
    source=before+end+after.replace('pause = _pause_record(line)',legacy).replace(
        "if pause and pause.get('lease')", "if pause.get('lease')")
    setup="""import json, tempfile, os
from pathlib import Path
from unittest.mock import patch
from gflo import gpu_turn
from gflo.budget import Budget
def measure(rows):
    with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,GPU_LEASE_DIR=d,GPU_LEASE_ID='a'):
        log=Path(d)/'pauses.jsonl'
        log.write_text('broken\\n'+'\\n'.join(map(json.dumps,rows)))
        data=dict(deadline=100,starts={'':1})
        with patch.object(gpu_turn.time,'time',return_value=10):
            budget=Budget(Path(d)/'budget')
            return gpu_turn.paused_between(1,10),budget._deadline(data)
a={'lease':'a','from':0,'to':4,'pid':321}
b=dict(a,pid=322,**{'from':3,'to':6})
"""
    return task(
        """Repair gflo.gpu_turn.paused_between. A damaged pauses.jsonl record can break all request
budgets. Ignore malformed rows individually, including non-objects, absent or invalid start, invalid
end, non-finite times, reversed spans and invalid pid. Timestamps must be finite JSON numbers
excluding booleans. A supplied pid must be a positive integer excluding booleans. Preserve valid
closed rows without pid and live open rows without to. Preserve lease isolation, deduplication,
clipping, process checks, short pause threshold, and the Budget deadline calculation. Do not edit the log.""",
        setup+"""for bad in (None,[],42,{'lease':'a'},dict(a,pid=[]),dict(a,pid=False),dict(a,pid=-1),
            dict(a,to='9'),dict(a,to=float('inf')),dict(a,to=-1),dict(a,**{'from':False}),
            dict(a,**{'from':float('-inf')})):
    assert measure([a,b,bad])==(5,105)
""",
        setup+"""assert measure([a,b,b,dict(b,lease='b',to=10),{'lease':'a','from':7,'to':9}])==(7,107)
assert measure([dict(a,to=0.1)])==(0,100)
with patch.object(gpu_turn,'_alive',return_value=True):
    assert measure([{'lease':'a','pid':29,'from':7}])==(3,103)
""",
        **{'gflo/gpu_turn':source,'gflo/budget':(root/'gflo/budget.py').read_text()})
