import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from bot import Store
from incremental import RowCheckpoint
from bandwidth import Traffic


class MemoryRows:
    def __init__(self):
        self.data = {}
        self.calls = []

    def read_rows(self, name):
        return (self.version, self.data.copy()) if self.data else None

    def commit_rows(self, name, previous, revision, updates, deleted):
        self.calls.append((len(updates), len(deleted)))
        if getattr(self, 'fail', False):
            raise ConnectionError
        for key in deleted:
            self.data.pop(key)
        self.data.update(updates)
        self.version = revision


class Changes(unittest.IsolatedAsyncioTestCase):
    async def test_partial_write_retry_delete_and_restore(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with patch.dict(os.environ, STATE_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            root = Path(directory)
            store = Store(root/'db')
            self.addCleanup(store.db.close)
            remote = MemoryRows()
            cp = RowCheckpoint(remote, 'bot')
            with store.db:
                store.db.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY AUTOINCREMENT, b BLOB)")
                store.db.executemany("INSERT INTO samples(b) VALUES(?)", [(b'abc',)] * 100)
            await cp.save(store)
            with store.db:
                store.db.execute("UPDATE samples SET b=? WHERE id=8", (b'\x00z',))
                store.db.execute("DELETE FROM samples WHERE id=100")
            remote.fail = True
            with self.assertRaises(ConnectionError):
                await cp.save(store)
            remote.fail = False
            await cp.save(store)
            self.assertEqual(remote.calls[-1], (1, 1))
            with sqlite3.connect(store.path) as other:
                other.execute("UPDATE samples SET b=NULL WHERE id=9")
            other.close()
            await cp.save(store)
            self.assertEqual(remote.calls[-1], (1, 0))
            await cp.save(store)
            self.assertEqual(len(remote.calls), 4)
            await RowCheckpoint(remote,'bot').restore(root/'copy')
            copy = sqlite3.connect(root/'copy')
            self.addCleanup(copy.close)
            self.assertEqual(copy.execute("SELECT b FROM samples WHERE id IN (8,9) ORDER BY id").fetchall(), [(b'\x00z',), (None,)])
            self.assertEqual(copy.execute('INSERT INTO samples DEFAULT VALUES').lastrowid,101)
            self.assertEqual(copy.execute('PRAGMA integrity_check').fetchone()[0], 'ok')


class PostgresStartupTests(unittest.TestCase):
    def run_init_rows(self, existing):
        from incremental import PostgresRows
        cursor = MagicMock()
        cursor.fetchall.return_value = existing
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor

        class Database(PostgresRows):
            @contextmanager
            def connection(self):
                yield connection

        Database().init_rows()
        return [call.args[0] for call in cursor.execute.call_args_list]

    def test_initialized_rls_tables_skip_ddl_on_startup(self):
        statements = self.run_init_rows([('halyava_revisions', True), ('halyava_rows', True)])
        self.assertEqual(len(statements), 1)
        self.assertIn('pg_class', statements[0])

    def test_missing_or_unprotected_table_gets_created_or_altered(self):
        statements = self.run_init_rows([('halyava_rows', False)])
        self.assertTrue(any('CREATE TABLE IF NOT EXISTS halyava_revisions' in s for s in statements))
        self.assertEqual(sum(s.startswith('ALTER TABLE ') for s in statements), 2)


class LookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_bulk_lookup_uses_logins_and_retains_missing_sources(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, AsyncMock
        from twitch_reader import Reader
        reader = Reader(SimpleNamespace(all_channels=['a', 'b', 'c']), 'test', {})
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        response.json = AsyncMock(return_value={'data': {'users': [
            {'login': 'b', 'stream': {'id': '1'}}, {'login': 'a', 'stream': None}]}})
        self.assertEqual(await reader.live_channels(session), {'b'})
        self.assertEqual(session.post.call_args.kwargs['json']['variables']['names'], ['a','b','c'])
        self.assertNotIn('c', reader.unavailable)


class TrafficTests(unittest.TestCase):
    def test_rollover_and_restart(self):
        tracker = Traffic()
        tracker.sample(500, '2027-01-01')
        tracker.sample(145000500, '2027-01-01')
        self.assertGreater(tracker.factor, 1)
        tracker.sample(200, '2027-01-01')
        self.assertGreaterEqual(tracker.month_bytes, 145000000)
        tracker.sample(210, '2027-02-01')
        self.assertEqual(tracker.month_bytes, 10)
        self.assertEqual(tracker.factor, 1)
