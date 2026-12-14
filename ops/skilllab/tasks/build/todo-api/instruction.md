Write `/workspace/server.py`, a small JSON HTTP API for todo items, using only the Python standard library:

```
python3 /workspace/server.py --port PORT --db FILE
```

It listens on `127.0.0.1:PORT` and keeps its data in the JSON file `FILE` (created when missing). Every response body is JSON (`Content-Type: application/json`), except the empty body of a 204.

A todo is `{"id": 1, "title": "Buy milk", "done": false, "due": "2026-12-24"}`; `due` is a date `YYYY-MM-DD` or `null`.

| Request | Answer |
|---|---|
| `GET /health` | 200 `{"ok": true}` |
| `POST /todos` with `{"title": ..., "due": ...}` (`due` optional) | 201 and the new todo, `done` false |
| `GET /todos` | 200 and the list of todos by `id`; `?done=true` or `?done=false` keeps only those, `?q=text` only titles containing `text` ignoring upper/lower case; both can be combined |
| `GET /todos/ID` | 200 and the todo |
| `PATCH /todos/ID` with any of `title`, `done`, `due` | 200 and the changed todo |
| `DELETE /todos/ID` | 204 |

Rules:

1. Ids are whole numbers from 1, each new todo one more than the last one ever created. An id is never used twice, even after deletes and restarts.
2. `title` is a string; it is trimmed and must then have 1 to 100 characters. `done` is `true` or `false`. `due` is `null` or a real calendar date `YYYY-MM-DD`.
3. A body that is not a JSON object, a field with a wrong value, or a field not listed above gives 400 and `{"error": "..."}` saying what is wrong; nothing changes.
4. An id that does not exist gives 404 with an `error`; so does any other path. A method a path does not support gives 405 with an `error`.
5. Every change is saved to the file before the answer is sent. Started again with the same file, the server has the same todos and continues the ids.
6. Several requests at the same time must be handled correctly: twenty todos created at once get twenty different ids and are all kept.

Make sure it actually works: it will be started and called by tests you do not see.
