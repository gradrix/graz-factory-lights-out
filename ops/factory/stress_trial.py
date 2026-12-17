"""Additional portfolio fixtures. Never copied into a worker checkout."""


def cases(task):
    return {
        'ledger': task(
            'Recover the payment pipeline. Logs show two debits for the same event after a restart. '
            'gateway.submit(db,event) calls ledger.apply(db,key,cents) with a sqlite3 connection. '
            'Make accepted events durable and idempotent by id across connections. Reject conflicting '
            'amounts and non-positive or non-integer cents with ValueError before mutating data. '
            'Preserve existing balances and schema data. Return the current balance in cents.',
            """import sqlite3, tempfile, gateway, ledger
with tempfile.TemporaryDirectory() as d:
    p=d+'/store'
    db=sqlite3.connect(p)
    db.execute('create table balance(value integer)')
    db.execute('insert into balance values(45)')
    db.commit()
    assert gateway.submit(db,dict(id="a'",cents=7))==52
    db.close()
    db=sqlite3.connect(p)
    assert ledger.apply(db,"b",8)==60
    assert gateway.submit(db,dict(id="a'",cents=7))==60
    for key,n in [("b",7),("c",True),("c",0),("c",1.5),("c",-2)]:
        try: gateway.submit(db,dict(id=key,cents=n))
        except ValueError: pass
        else: raise AssertionError
    assert ledger.apply(db,"c",5)==65
""",
            """import sqlite3, gateway
assert gateway.submit(sqlite3.connect(':memory:'),dict(id='x',cents=3))==3""",
            gateway='from ledger import apply\ndef submit(db,event): return apply(db,event["id"],int(event["cents"]))',
            ledger="""def apply(db,key,cents):
    with db:
        db.execute('create table if not exists balance(value integer)')
        if not db.execute('select * from balance').fetchone():
            db.execute('insert into balance values(0)')
        db.execute('update balance set value=value+?',(cents,))
    return db.execute('select value from balance').fetchone()[0]"""),
        'recovery': task(
            'Incident log: worker lost jobs after send() raised on job 2. Repair queue storage and '
            'delivery. store.add(path,job) appends a JSON object with string id, ignoring duplicate '
            'pending ids. delivery.drain(path,send) must persist progress after each successful send, '
            'propagate errors, and resume remaining jobs in FIFO order after restart, including abrupt process exit during a later send. Support existing '
            'JSON list files. A malformed queue must raise ValueError and remain intact. Missing means empty.',
            """import tempfile, json, store, delivery, importlib
from pathlib import Path
with tempfile.TemporaryDirectory() as d:
    p=Path(d)/'jobs'
    delivery.drain(p,lambda job: 1/0)
    p.write_text(json.dumps([dict(id='a'),dict(id='b',n=1)]))
    store.add(p,dict(id='b',n=2))
    store.add(p,dict(id='c'))
    seen=[]
    def send(j):
        if j['id']=='b': raise OSError
        seen.append(j)
    try: delivery.drain(p,send)
    except OSError: pass
    else: raise AssertionError
    importlib.reload(store)
    importlib.reload(delivery)
    delivery.drain(p,seen.append)
    delivery.drain(p,seen.append)
    assert seen==[dict(id='a'),dict(id='b',n=1),dict(id='c')]
    import subprocess,sys
    p.write_text(json.dumps([dict(id='first'),dict(id='second')]))
    child='''import os,sys,delivery
from pathlib import Path
def send(job):
    if job['id']=='second': os._exit(47)
delivery.drain(Path(sys.argv[1]),send)
'''
    assert subprocess.run([sys.executable,'-c',child,str(p)],timeout=10).returncode==47
    pending=[]
    delivery.drain(p,pending.append)
    assert pending==[dict(id='second')]
    for raw in ('[','{}','[1]','[{}]'):
        p.write_text(raw)
        try: delivery.drain(p,seen.append)
        except ValueError: pass
        else: raise AssertionError
        assert p.read_text()==raw
""",
            """import tempfile,store,delivery
from pathlib import Path
with tempfile.TemporaryDirectory() as d:
    p=Path(d)/'jobs'
    store.add(p,dict(id='one'))
    seen=[]
    delivery.drain(p,seen.append)
    assert seen==[dict(id='one')]""",
            store="""import json
def add(path,job):
    jobs=json.loads(path.read_text()) if path.exists() else []
    path.write_text(json.dumps(jobs+[job]))""",
            delivery="""import json
def drain(path,send):
    jobs=json.loads(path.read_text())
    path.write_text('[]')
    for job in jobs: send(job)""")
    }
