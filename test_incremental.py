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


class VersionedRows(MemoryRows):
    """Model the PostgreSQL compare-and-swap including ambiguous commits."""
    def commit_rows(self, name, previous, revision, updates, deleted):
        if getattr(self, 'version', None) == revision:
            return
        if getattr(self, 'version', None) != previous:
            from incremental import ConcurrentWriter
            raise ConcurrentWriter('Concurrent state writer detected')
        super().commit_rows(name, previous, revision, updates, deleted)


class OverlapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STATE_ENCRYPTION_KEY=Fernet.generate_key().decode()))
        self.root = Path(directory)
        self.remote = VersionedRows()
        self.old = Store(self.root/'old.db')
        self.addCleanup(self.old.db.close)
        self.old.set('traffic_v1', 'initial report')
        self.old.ensure_user(10)
        self.older = RowCheckpoint(self.remote)
        await self.older.save(self.old)
        self.newer = RowCheckpoint(self.remote)
        await self.newer.restore(self.root/'new.db')
        self.new = Store(self.root/'new.db')
        self.addCleanup(self.new.db.close)

    async def test_shutdown_counter_replaced_row_id_does_not_break_new_bot(self):
        self.old.set('traffic_v1', 'shutdown report')
        await self.older.save(self.old)
        # Both processes can pick the same new rowid for different meta keys.
        self.new.set('offset', '112')
        self.new.set('traffic_v1', 'current report')
        self.new.toggle(10, 'caser')
        await self.newer.save(self.new)
        self.new.ensure_user(20)
        await self.newer.save(self.new)
        await RowCheckpoint(self.remote).restore(self.root/'check.db')
        check = Store(self.root/'check.db')
        self.addCleanup(check.db.close)
        self.assertEqual(check.get('traffic_v1'), 'current report')
        self.assertEqual(check.get('offset'), '112')
        self.assertEqual(check.preferences(10), {'caser'})
        self.assertEqual(check.db.execute("SELECT count(*) FROM users").fetchone()[0], 2)

    async def test_mixed_writer_changes_remain_protected(self):
        self.old.set('traffic_v1', 'shutdown report')
        self.old.set_banned(10, True)
        await self.older.save(self.old)
        self.new.set('traffic_v1', 'current report')
        self.new.toggle(10, 'caser')
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, 'Concurrent state writer'):
                await self.newer.save(self.new)
        self.assertEqual(self.remote.version, self.older.version)
        self.assertIsNotNone(self.newer.pending)

    async def test_scanner_never_rebases(self):
        self.remote = VersionedRows()
        scanner = RowCheckpoint(self.remote, 'scanner')
        await scanner.save(self.old)
        replacement = RowCheckpoint(self.remote, 'scanner')
        await replacement.restore(self.root/'replacement.db')
        self.old.set('traffic_v1', 'shutdown report')
        await scanner.save(self.old)
        self.new.set('traffic_v1', 'current report')
        with self.assertRaisesRegex(RuntimeError, 'Concurrent state writer'):
            await replacement.save(self.new)
        self.assertEqual(self.remote.version, scanner.version)

    async def test_new_writer_between_read_and_retry_is_not_overwritten(self):
        from incremental import read_cache
        self.old.set('traffic_v1', 'shutdown report')
        await self.older.save(self.old)
        before = self.remote.read_rows('bot')
        self.old.set_banned(10, True)
        with sqlite3.connect(self.old.path) as copy:
            later = read_cache(copy)
        copy.close()

        def write_after_read(name):
            self.older.sync(later)
            return before

        self.new.set('offset', '112')
        with patch.object(self.remote, 'read_rows', side_effect=write_after_read):
            with self.assertRaisesRegex(RuntimeError, 'Concurrent state writer'):
                await self.newer.save(self.new)
        with self.assertRaisesRegex(RuntimeError, 'Concurrent state writer'):
            await self.newer.save(self.new)
        self.assertEqual(self.remote.version, self.older.version)
        self.assertEqual(self.newer.decode_rows(self.remote.data), later)

    async def test_lost_ack_on_reconciliation_retries_same_revision(self):
        self.old.set('traffic_v1', 'shutdown report')
        await self.older.save(self.old)
        commit = self.remote.commit_rows

        def lose_ack(*args):
            commit(*args)
            raise ConnectionError('ack lost')

        self.new.set('offset', '112')
        with patch.object(self.remote, 'commit_rows', side_effect=lose_ack):
            with self.assertRaises(ConnectionError):
                await self.newer.save(self.new)
        committed = self.remote.version
        await self.newer.save(self.new)
        self.assertEqual(self.newer.version, committed)
        self.assertIsNone(self.newer.pending)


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
