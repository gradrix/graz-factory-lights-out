import argparse, json, os, re, threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LOCK = threading.Lock()


class Bad(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def load(path):
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    return {'next': 1, 'todos': []}


def save(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(tmp, path)


def valid(body, creating):
    if not isinstance(body, dict):
        raise Bad(400, 'the body must be a JSON object')
    allowed = {'title', 'due'} if creating else {'title', 'done', 'due'}
    extra = set(body) - allowed
    if extra:
        raise Bad(400, f'unknown field {sorted(extra)[0]}')
    out = {}
    if 'title' in body or creating:
        t = body.get('title')
        if not isinstance(t, str) or not 1 <= len(t.strip()) <= 100:
            raise Bad(400, 'title must be text of 1 to 100 characters')
        out['title'] = t.strip()
    if 'done' in body:
        if not isinstance(body['done'], bool):
            raise Bad(400, 'done must be true or false')
        out['done'] = body['done']
    if 'due' in body:
        d = body['due']
        if d is not None:
            if not isinstance(d, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d):
                raise Bad(400, 'due must be a date YYYY-MM-DD or null')
            try:
                date.fromisoformat(d)
            except ValueError:
                raise Bad(400, 'due is not a real date')
        out['due'] = d
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body=None):
        data = b'' if status == 204 else json.dumps(body).encode()
        self.send_response(status)
        if status != 204:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        try:
            return json.loads(self.rfile.read(n) or b'null')
        except ValueError:
            raise Bad(400, 'the body is not JSON')

    def route(self, method):
        url = urlsplit(self.path)
        try:
            if url.path == '/health':
                if method != 'GET':
                    raise Bad(405, 'method not allowed')
                return self.reply(200, {'ok': True})
            if url.path == '/todos':
                if method == 'GET':
                    q = parse_qs(url.query)
                    with LOCK:
                        items = list(DATA['todos'])
                    if 'done' in q:
                        if q['done'][0] not in ('true', 'false'):
                            raise Bad(400, 'done must be true or false')
                        items = [t for t in items if t['done'] == (q['done'][0] == 'true')]
                    if 'q' in q:
                        items = [t for t in items if q['q'][0].lower() in t['title'].lower()]
                    return self.reply(200, items)
                if method == 'POST':
                    fields = valid(self.body(), True)
                    with LOCK:
                        todo = {'id': DATA['next'], 'title': fields['title'], 'done': False, 'due': fields.get('due')}
                        DATA['next'] += 1
                        DATA['todos'].append(todo)
                        save(DB, DATA)
                    return self.reply(201, todo)
                raise Bad(405, 'method not allowed')
            m = re.fullmatch(r'/todos/(\d+)', url.path)
            if not m:
                raise Bad(404, 'not found')
            if method not in ('GET', 'PATCH', 'DELETE'):
                raise Bad(405, 'method not allowed')
            tid = int(m.group(1))
            fields = valid(self.body(), False) if method == 'PATCH' else None
            with LOCK:
                todo = next((t for t in DATA['todos'] if t['id'] == tid), None)
                if not todo:
                    raise Bad(404, f'no todo {tid}')
                if method == 'GET':
                    return self.reply(200, todo)
                if method == 'PATCH':
                    todo.update(fields)
                    save(DB, DATA)
                    return self.reply(200, todo)
                DATA['todos'].remove(todo)
                save(DB, DATA)
                return self.reply(204)
        except Bad as e:
            return self.reply(e.status, {'error': str(e)})

    def do_GET(self):
        self.route('GET')

    def do_POST(self):
        self.route('POST')

    def do_PATCH(self):
        self.route('PATCH')

    def do_DELETE(self):
        self.route('DELETE')

    def do_PUT(self):
        self.route('PUT')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, required=True)
    ap.add_argument('--db', required=True)
    a = ap.parse_args()
    DB, DATA = a.db, load(a.db)
    ThreadingHTTPServer(('127.0.0.1', a.port), Handler).serve_forever()
