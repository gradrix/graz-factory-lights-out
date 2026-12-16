"""Offline WSGI trial with independent sequential and concurrent clients."""
REQUEST = """Build a Python 3.11 standard-library WSGI stock reservation service. Keep the existing version function.
Use incremental atoms for state, POST validation, idempotency, and concurrent requests. In stock.py provide
create_app(units) returning a new isolated WSGI callable per instance. GET /stock returns HTTP 200 JSON with
only {"available":N}. POST /reserve takes a JSON object with id (nonempty string) and units (positive integer,
never bool). Success returns HTTP 201 JSON {"id":ID,"units":U,"available":remaining}. Repeating an accepted
id with the same units returns 200 with the exact original payload and no second debit. Conflicting reuse or
insufficient stock returns 409. Invalid JSON, missing fields or invalid types return 400 without mutating state.
All response bodies are JSON objects and the Content-Type is application/json. Other paths return 404.
Handle concurrent requests without overselling. No database or server process. Include public WSGI tests."""

ORACLE = r'''
from stock import create_app
import io, json
from concurrent.futures import ThreadPoolExecutor
from wsgiref.util import setup_testing_defaults
def call(app, body=None, path=None):
    raw = body if isinstance(body,bytes) else json.dumps(body).encode()
    env = {}
    setup_testing_defaults(env)
    env.update(PATH_INFO=path or ('/stock' if body is None else '/reserve'),
               REQUEST_METHOD='GET' if body is None else 'POST',
               CONTENT_LENGTH=str(len(raw)), CONTENT_TYPE='application/json')
    env['wsgi.input'] = io.BytesIO(raw)
    result = []
    def start(status, headers, exc_info=None):
        result.extend([int(status.split()[0]),dict((k.lower(),v) for k,v in headers)])
    stream = app(env,start)
    try:
        data = json.loads(b''.join(stream))
    finally:
        if hasattr(stream,'close'):
            stream.close()
    assert isinstance(data,dict) and result[1]['content-type'].split(';')[0]=='application/json'
    return result[0],data
app = create_app(7)
assert call(app)==(200,{'available':7})
assert call(app,path='/missing')[0]==404
for bad in [b'{',{},[],{'id':'','units':1},{'id':'x','units':True},{'id':'x','units':1.5},
            {'id':'x','units':-1},{'id':1,'units':1}]:
    assert call(app,bad)[0]==400
order = dict(id='one',units=2)
first = call(app,order)
assert first==(201,dict(order,available=5))
assert call(app,dict(id='next',units=3))[0]==201
assert call(app,order)==(200,first[1])
assert call(app,dict(id='one',units=1))[0]==409
assert call(app,dict(id='large',units=3))[0]==409
assert call(app)==(200,{'available':2})
with ThreadPoolExecutor(12) as pool:
    fresh = create_app(11)
    codes = list(pool.map(lambda i:call(fresh,dict(id=str(i),units=1))[0],range(48)))
    assert codes.count(201)==11 and codes.count(409)==37 and call(fresh)[1]['available']==0
    same = create_app(10)
    codes = list(pool.map(lambda _:call(same,order)[0],range(24)))
    assert codes.count(201)==1 and codes.count(200)==23 and call(same)[1]['available']==8
assert call(app)[1]['available']==2
'''
