"""Encrypted PostgreSQL rows with a local SQLite working copy."""
import asyncio
import base64
import hashlib
import json
import logging
import os
import sqlite3
import uuid
import zlib
from collections import defaultdict
from contextlib import closing

from cryptography.fernet import Fernet
from psycopg2.extras import execute_values

from bandwidth import traffic


class ConcurrentWriter(RuntimeError):
    """The checkpoint revision no longer belongs to this SQLite copy."""


def encode_blob(value):
    return {'bytes': base64.b64encode(value).decode('ascii')}


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def read_cache(db):
    schema = db.execute("""
        SELECT type,name,sql FROM sqlite_master
        WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite!_%' ESCAPE '!'
        ORDER BY type,name
    """).fetchall()
    data = {('', 0): tuple(schema)}
    tables = [name for kind, name, _ in schema if kind == 'table']
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        tables.append('sqlite_sequence')
    for table in tables:
        for row in db.execute('SELECT rowid,* FROM ' + quote(table)):
            data[table, row[0]] = row[1:]
    return data


def rebuild(path, data):
    tables = defaultdict(list)
    for (table, rowid), values in data.items():
        if table:
            tables[table].append((rowid, *values))
    temporary = path.with_suffix('.restoring')
    temporary.unlink(missing_ok=True)
    with closing(sqlite3.connect(temporary)) as db, db:
        for kind, table, sql in data['', 0]:
            if kind == 'table':
                db.execute(sql)
        # AUTOINCREMENT inserts create sequence entries automatically.
        for table in sorted(tables, key=lambda t: t == 'sqlite_sequence'):
            if table == 'sqlite_sequence':
                db.execute('DELETE FROM sqlite_sequence')
            rows = tables[table]
            placeholders = ','.join('?' for _ in rows[0])
            columns = [quote(r[1]) for r in db.execute('PRAGMA table_info('+quote(table)+')')]
            fields = ','.join(['rowid', *columns])
            db.executemany(f'INSERT INTO {quote(table)} ({fields}) VALUES ({placeholders})', rows)
        for kind, _, sql in data['', 0]:
            if kind != 'table':
                db.execute(sql)
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or read_cache(db) != data:
            raise RuntimeError('Restored database failed row verification')
    temporary.replace(path)


class RowCheckpoint:
    def __init__(self, database, name='bot'):
        self.database = database
        self.name = name
        self.cipher = Fernet(os.environ['STATE_ENCRYPTION_KEY'].encode())
        self.key = base64.urlsafe_b64decode(os.environ['STATE_ENCRYPTION_KEY'])
        self.lock = asyncio.Lock()
        self.saved_changes = None
        self.previous = {}
        self.version = None
        self.pending = None

    def row_key(self, table, rowid):
        # Some SQLite rowids are Telegram IDs. Keep identifiers opaque on disk.
        identity = json.dumps([self.name, table, rowid]).encode()
        return hashlib.blake2b(identity, key=self.key, digest_size=16).hexdigest()

    def restore_sync(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        state = self.database.read_rows(self.name)
        if state is None:
            encrypted = self.database.load(self.name)
            if not encrypted:
                raise RuntimeError('Missing initial state for ' + self.name)
            raw = self.cipher.decrypt(encrypted)
            path.write_bytes(zlib.decompress(raw[1:]) if raw.startswith(b'Z') else raw)
            with closing(sqlite3.connect(path)) as db:
                if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Invalid legacy database')
                self.sync(read_cache(db))
            return
        version, rows = state
        data = self.decode_rows(rows)
        rebuild(path, data)
        self.version, self.previous = version, data

    def decode_rows(self, rows):
        data = {}
        for key, payload in rows.items():
            raw = zlib.decompress(self.cipher.decrypt(payload))
            table, rowid, values = json.loads(raw, object_hook=lambda obj: base64.b64decode(obj['bytes']))
            if self.row_key(table, rowid) != key:
                raise RuntimeError('Invalid state row identity')
            data[table, rowid] = tuple(values) if table else tuple(map(tuple, values))
        return data

    def traffic_only_change(self, latest):
        # Store.set uses INSERT OR REPLACE. The same meta key can therefore
        # move between rowids while a rolling deployment is switching over.
        changed = False
        for key in self.previous.keys() | latest.keys():
            old, new = self.previous.get(key), latest.get(key)
            if old == new:
                continue
            if key[0] != 'meta' or any(row is not None and row[0] != 'traffic_v1'
                                        for row in (old, new)):
                return False
            changed = True
        return changed

    async def restore(self, path):
        await asyncio.to_thread(self.restore_sync, path)

    def flush(self):
        revision, current, updates, removed = self.pending
        try:
            self.database.commit_rows(self.name, self.version, revision, updates, removed)
        except ConcurrentWriter:
            if self.name != 'bot' or self.version is None:
                raise
            # A previous release may have saved its final egress estimate
            # after this process restored. Verify every other encrypted row
            # before rebuilding the delta against that exact revision.
            state = self.database.read_rows(self.name)
            if not state:
                raise
            version, rows = state
            latest = self.decode_rows(rows)
            if not self.traffic_only_change(latest):
                raise
            updates, removed = self.delta(latest, current)
            self.previous, self.version = latest, version
            self.pending = (revision, current, updates, removed)
            # Keep the same CAS and idempotency checks even on this retry.
            self.database.commit_rows(self.name, version, revision, updates, removed)
            logging.getLogger('halyava').info('Bot checkpoint reconciled a traffic-only revision')
        self.previous, self.version = current, revision
        self.pending = None

    def delta(self, previous, current):
        updates = {}
        for identity, values in current.items():
            if previous.get(identity) == values:
                continue
            raw = json.dumps([*identity, values], default=encode_blob, separators=(',', ':')).encode()
            updates[self.row_key(*identity)] = self.cipher.encrypt(zlib.compress(raw, 3))
        removed = [self.row_key(*identity) for identity in previous.keys() - current.keys()]
        return updates, removed

    def sync(self, current):
        if self.pending:
            self.flush()
        updates, removed = self.delta(self.previous, current)
        if updates or removed:
            self.pending = (uuid.uuid4().hex, current, updates, removed)
            self.flush()

    def save_copy(self, copy):
        with closing(copy):
            self.sync(read_cache(copy))

    async def save(self, store):
        async with self.lock:
            changes = (store.db.total_changes, store.db.execute('PRAGMA data_version').fetchone()[0])
            if changes == self.saved_changes and not self.pending:
                return
            if store.db.in_transaction:
                raise RuntimeError('Cannot persist uncommitted state')
            copy = sqlite3.connect(':memory:', check_same_thread=False)
            store.db.backup(copy)
            task = asyncio.create_task(asyncio.to_thread(self.save_copy, copy))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            self.saved_changes = changes


class PostgresRows:
    def init_rows(self):
        with self.connection() as conn, conn.cursor() as cur:
            definitions = {
                'halyava_revisions': "CREATE TABLE IF NOT EXISTS halyava_revisions("
                    "name text PRIMARY KEY, revision text NOT NULL, row_count bigint NOT NULL)",
                'halyava_rows': "CREATE TABLE IF NOT EXISTS halyava_rows("
                    "name text NOT NULL, row_key text NOT NULL, payload bytea NOT NULL, "
                    "PRIMARY KEY(name,row_key))",
            }
            cur.execute("""
                SELECT c.relname, c.relrowsecurity
                FROM pg_class AS c
                WHERE c.oid IN (to_regclass('halyava_revisions'), to_regclass('halyava_rows'))
            """)
            ready = {name: bool(rls) for name, rls in cur.fetchall()}
            for name, statement in definitions.items():
                if name not in ready:
                    cur.execute(statement)
                    ready[name] = False
            # ALTER TABLE takes a strong lock. Avoid it on every service restart
            # when both existing tables already have RLS enabled.
            for name in definitions:
                if not ready[name]:
                    cur.execute(f'ALTER TABLE {name} ENABLE ROW LEVEL SECURITY')

    def read_rows(self, name):
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute('SELECT revision,row_count,row_key,payload FROM halyava_revisions '
                        'LEFT JOIN halyava_rows USING(name) WHERE name=%s', (name,))
            first = cur.fetchone()
            if first is None:
                return None
            revision, count, key, payload = first
            if key is None:
                raise RuntimeError('Missing PostgreSQL state rows')
            rows = {key: bytes(payload)}
            rows.update((key, bytes(payload)) for _, _, key, payload in cur)
            if len(rows) != count:
                raise RuntimeError('Incomplete PostgreSQL state')
            return revision, rows

    def commit_rows(self, name, previous, revision, updates, deleted):
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s)); '
                        'SELECT revision FROM halyava_revisions WHERE name=%s', ('halyava:'+name, name))
            head = cur.fetchone()
            if head and head[0] == revision:
                return  # Connection lost after a successful COMMIT.
            if (head and head[0]) != previous:
                raise ConcurrentWriter('Concurrent state writer detected')
            if deleted:
                cur.execute('DELETE FROM halyava_rows WHERE name=%s AND row_key=ANY(%s)', (name, deleted))
            if updates:
                execute_values(cur, """
                    INSERT INTO halyava_rows(name,row_key,payload) VALUES %s
                    ON CONFLICT(name,row_key) DO UPDATE SET payload=excluded.payload
                """, [(name, k, v.decode('ascii')) for k, v in updates.items()], page_size=200)
            cur.execute("""
                INSERT INTO halyava_revisions(name,revision,row_count)
                SELECT %s,%s,count(*) FROM halyava_rows WHERE name=%s
                ON CONFLICT(name) DO UPDATE SET revision=excluded.revision,row_count=excluded.row_count
            """, (name, revision, name))
            traffic.add('Supabase', sum(map(len, updates.values())) + 64*(len(updates)+len(deleted)) + 600)
