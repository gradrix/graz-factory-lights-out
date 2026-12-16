"""Durable delivery receipts. The caller verifies repository access on every lookup."""
from contextlib import closing
import hashlib
import json
import re
import secrets
import sqlite3
import time


class Unconfirmed(Exception):
    """A previous write may have landed. Never repeat the POST on uncertainty."""


def submit(factory, operation, token, call, path, payload, result, validate=lambda: None, *, check_only=False):
    # The thread timestamp is a precondition, not part of the message identity.
    # Refreshing the thread after a timeout must not make a retry a new write.
    key = hashlib.sha256(json.dumps([token,path,payload],sort_keys=True).encode()).hexdigest()
    if operation is not None and (not isinstance(operation,str) or not re.fullmatch('[a-f0-9]{32}', operation)):
        raise ValueError('Invalid submission ID.')
    fingerprint = hashlib.sha256(json.dumps([path,payload],sort_keys=True).encode()).hexdigest()
    directory = factory/'.submissions'
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    with closing(sqlite3.connect(directory/'receipts.sqlite')) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS receipts (key TEXT PRIMARY KEY, marker TEXT, result TEXT, at REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, digest TEXT, marker TEXT)')
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT digest,marker FROM operations WHERE id=?',(operation,)).fetchone()
            if previous and previous[0] != fingerprint:
                raise ValueError('Submission ID already used for a different request.')
            if previous:
                row = db.execute('SELECT marker,result FROM receipts WHERE marker=?',(previous[1],)).fetchone()
                if not row:
                    raise Unconfirmed
            else:
                row = db.execute('SELECT marker,result FROM receipts WHERE key=? AND (result IS NULL OR at>=?)',
                                 (key,time.time()-600)).fetchone()
                if not row and not check_only:
                    # Keep older operation receipts reachable when the short duplicate window ends.
                    db.execute('UPDATE receipts SET key=marker WHERE key=?',(key,))
                if row and operation:
                    db.execute('INSERT INTO operations VALUES (?,?,?)',(operation,fingerprint,row[0]))
            if row:
                marker, saved = row
                if saved:
                    return dict(json.loads(saved), recovered=True)
            else:
                if check_only:
                    raise Unconfirmed
                validate()
                marker = '<!-- factory-receipt:'+secrets.token_hex(16)+' -->'
                db.execute('INSERT INTO receipts VALUES (?,?,NULL,NULL)',(key,marker))
                if operation:
                    db.execute('INSERT INTO operations VALUES (?,?,?)',(operation,fingerprint,marker))
        # Commit before sending. A crash here leaves a read-only reconciliation
        # path, even if the remote service is slow or its first page is stale.
        if not row:
            try:
                response = call(token,path,dict(payload,body=payload['body']+'\n\n'+marker))
            except PermissionError:
                with db:
                    db.execute('DELETE FROM operations WHERE marker=?',(marker,))
                    db.execute('DELETE FROM receipts WHERE key=? AND marker=?',(key,marker))
                raise
            except OSError:
                response = None
        else:
            response = None
        if response is None:
            query = '?state=all&type=issues&sort=created&direction=desc&' if path.endswith('/issues') else '?'
            try:
                for page in range(1,6):
                    items = call(token,path+query+f'limit=50&page={page}')
                    response = next((item for item in items if marker in (item.get('body') or '')),None)
                    if response or not items:
                        break
            except OSError as exc:
                raise Unconfirmed from exc
            if not response:
                raise Unconfirmed
            receipt = dict(result(response), recovered=True)
        else:
            receipt = result(response)
        with db:
            db.execute('UPDATE receipts SET result=?,at=? WHERE marker=? AND result IS NULL',
                       (json.dumps(receipt),time.time(),marker))
        return receipt
