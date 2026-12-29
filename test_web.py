import asyncio
import os
import tempfile
import unittest
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

from bot import Store
from web import webhook
from web import Checkpoints, persist_bot_state
from cryptography.fernet import Fernet


class FakeRequest:
    def __init__(self, app, update):
        self.app = app
        self.headers = {'X-Telegram-Bot-Api-Secret-Token': 'test-secret'}
        self.update = update

    async def json(self):
        return self.update


class ScannerHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_render_waits_with_healthy_webhook_then_starts_without_probe(self):
        from unittest.mock import MagicMock, patch
        from web import schedule_scanner, health
        app = {'healthy': True, 'bot': MagicMock(), 'lock': asyncio.Lock(),
               'store': MagicMock(), 'persist_event': asyncio.Event()}
        app['bot'].update = AsyncMock()
        app['store'].get.return_value = '0'
        started = asyncio.Event()
        async def start(_):
            started.set()
        with patch.dict(os.environ, ENABLE_SCANNER='1', RENDER='true',
                        WEBHOOK_SECRET='test-secret', SCANNER_HANDOFF_SECONDS='0.15'), \
                patch('scanner_host.start', side_effect=start):
            await schedule_scanner(app)
            self.assertEqual(app['scanner_status']['telegram'], 'starting')
            self.assertFalse(started.is_set())
            reply = await webhook(FakeRequest(app, {'update_id': 10, 'message': {}}))
            self.assertEqual(reply.status, 200)
            app['bot'].update.assert_awaited_once()
            await asyncio.wait_for(app['scanner_boot'], 1)
            self.assertTrue(started.is_set())
            self.assertEqual((await health(FakeRequest(app, {}))).status, 200)

    async def test_cancel_during_handoff_does_not_start_or_save_scanner(self):
        from unittest.mock import patch
        from web import schedule_scanner, cleanup
        app = {'healthy': True, 'session': AsyncMock()}
        with patch.dict(os.environ, ENABLE_SCANNER='1', RENDER='true', SCANNER_HANDOFF_SECONDS='60'), \
                patch('scanner_host.start', new=AsyncMock()) as start:
            await schedule_scanner(app)
            await asyncio.sleep(0)
            await cleanup(app)
            self.assertTrue(app['scanner_boot'].cancelled())
            start.assert_not_awaited()
            app['session'].close.assert_awaited_once()

    async def test_changed_scanner_checkpoint_is_reloaded_before_use(self):
        from unittest.mock import patch
        from test_incremental import VersionedRows
        from scanner_host import restore_current
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, STATE_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            root = Path(directory)
            remote = VersionedRows()
            previous = Checkpoints(remote, 'scanner')
            store = Store(root/'previous.db')
            store.set('last_seen', '10')
            await previous.save(store)
            store.set('last_seen', '11')
            with sqlite3.connect(store.path) as conn:
                from incremental import read_cache
                final = read_cache(conn)
            conn.close()
            store.db.close()
            calls = []
            def revision(name):
                calls.append(name)
                if len(calls) == 1:
                    previous.sync(final)
                return remote.version
            remote.read_revision = revision
            checkpoint = await restore_current(remote, root/'next.db')
            self.assertEqual(calls, ['scanner', 'scanner'])
            self.assertEqual(checkpoint.version, remote.version)
            restored = Store(root/'next.db')
            try:
                self.assertEqual(restored.get('last_seen'), '11')
            finally:
                restored.db.close()
            self.assertEqual(len(remote.calls), 2)

    async def test_bot_queue_restore_rechecks_revision_before_dispatch(self):
        from unittest.mock import patch
        from test_incremental import VersionedRows
        from scanner_host import restore_current
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, STATE_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            root = Path(directory)
            remote = VersionedRows()
            previous = Checkpoints(remote)
            store = Store(root/'previous.db')
            try:
                store.toggle(1, 'magicdrop')
                store.enqueue(-100, 8, {'magicdrop'})
                await previous.save(store)
                stale = remote.read_rows('bot')
                store.finish(store.pending()[0]['id'], 'sent')
                await previous.save(store)
                latest = remote.read_rows('bot')
            finally:
                store.db.close()
            remote.read_revision = lambda name: remote.version if name == 'bot' else None
            with patch.object(remote, 'read_rows', side_effect=[stale, latest]):
                await restore_current(remote, root/'next.db', 'bot')
            restored = Store(root/'next.db')
            try:
                self.assertFalse(restored.pending())
            finally:
                restored.db.close()

    async def test_cancel_during_restore_waits_for_copy_and_skips_workers(self):
        from scanner_host import restore_current
        from unittest.mock import MagicMock, patch
        database = MagicMock()
        entered, release = asyncio.Event(), asyncio.Event()
        async def restore(path):
            entered.set()
            await release.wait()
        with tempfile.TemporaryDirectory() as directory, patch('incremental.RowCheckpoint') as checkpoint:
            checkpoint.return_value.restore = restore
            task = asyncio.create_task(restore_current(database, Path(directory)/'db'))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            database.read_revision.assert_not_called()

    async def test_admin_can_view_home_during_handoff(self):
        from admin import Admin
        from bot import Bot
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory)/'db')
            bot = Bot('test', store, -1, [])
            bot.api = AsyncMock()
            bot.admin = Admin(bot, {'scanner_status': {'telegram': 'starting'}}, {7})
            try:
                await bot.update({'message': {'from': {'id': 7}, 'chat': {'type': 'private', 'id': 7},
                                              'message_id': 99, 'text': '/admin'}})
                self.assertIn('adm:home', str(bot.api.call_args.kwargs))
            finally:
                store.db.close()

    async def test_admin_jobs_wait_for_ready_scanner(self):
        from web import run_admin_jobs
        from unittest.mock import MagicMock
        admin = MagicMock()
        admin.worker = AsyncMock()
        ready = asyncio.Event()
        app = {'scanner_boot': asyncio.create_task(ready.wait())}
        jobs = asyncio.create_task(run_admin_jobs(app, admin))
        await asyncio.sleep(0)
        admin.worker.assert_not_awaited()
        ready.set()
        await asyncio.wait_for(jobs, 1)
        admin.worker.assert_awaited_once()


class WebhookReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_flushes_real_changes_without_forcing_traffic_revision(self):
        from web import cleanup
        from test_incremental import VersionedRows
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, STATE_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            store = Store(Path(directory) / 'bot.db')
            remote = VersionedRows()
            checkpoint = Checkpoints(remote)
            store.set('traffic_v1', 'unchanged')
            await checkpoint.save(store)
            store.set('offset', 42)
            app = {'store': store, 'checkpoint': checkpoint, 'session': AsyncMock(),
                   'traffic_worker': asyncio.create_task(asyncio.sleep(10))}
            await cleanup(app)
            app['session'].close.assert_awaited_once()
            await Checkpoints(remote).restore(Path(directory) / 'copy.db')
            restored = Store(Path(directory) / 'copy.db')
            try:
                self.assertEqual(restored.get('traffic_v1'), 'unchanged')
                self.assertEqual(restored.get('offset'), '42')
            finally:
                restored.db.close()

    async def test_cleanup_closes_connections_after_real_conflict(self):
        from web import cleanup
        from unittest.mock import MagicMock
        from incremental import ConcurrentWriter
        app = {'store': MagicMock(), 'checkpoint': AsyncMock(),
               'session': AsyncMock(), 'snapshot_db': MagicMock()}
        app['checkpoint'].save.side_effect = ConcurrentWriter('conflict')
        with self.assertRaises(ConcurrentWriter):
            await cleanup(app)
        app['store'].db.close.assert_called_once()
        app['session'].close.assert_awaited_once()
        app['snapshot_db'].close.assert_called_once()

    async def test_background_save_does_not_hold_command_lock(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def save(store):
            entered.set()
            await release.wait()
        checkpoint = type('Checkpoint', (), {'save': staticmethod(save)})()
        app = {'lock': asyncio.Lock(), 'persist_event': asyncio.Event(),
               'checkpoint': checkpoint, 'store': None}
        app['persist_event'].set()
        task = asyncio.create_task(persist_bot_state(app))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(app['lock'].acquire(), .2)
            app['lock'].release()
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_snapshot_restores_and_detects_other_sqlite_connections(self):
        from test_incremental import MemoryRows as MemoryDatabase
        old = os.environ.get('STATE_ENCRYPTION_KEY')
        os.environ['STATE_ENCRYPTION_KEY'] = Fernet.generate_key().decode()
        try:
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / 'source.db'
                store = Store(source)
                database = MemoryDatabase()
                checkpoint = Checkpoints(database, 'scanner')
                await checkpoint.save(store)
                other = sqlite3.connect(source)
                other.execute("INSERT INTO meta(key,value) VALUES('external','kept')")
                other.commit(); other.close()
                await checkpoint.save(store)
                target = Path(directory) / 'restored.db'
                await checkpoint.restore(target)
                restored = Store(target)
                self.assertEqual(restored.get('external'), 'kept')
                store.db.close(); restored.db.close()
        finally:
            if old is None: os.environ.pop('STATE_ENCRYPTION_KEY', None)
            else: os.environ['STATE_ENCRYPTION_KEY'] = old

    async def test_webhook_acknowledges_local_update_when_checkpoint_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'bot.sqlite3')
            bot = type('FakeBot', (), {'update': AsyncMock()})()
            checkpoint = type('FakeCheckpoint', (), {
                'save': AsyncMock(side_effect=RuntimeError('GitHub unavailable')),
            })()
            app = {
                'lock': asyncio.Lock(),
                'store': store,
                'bot': bot,
                'checkpoint': checkpoint,
                'healthy': True,
                'persist_event': asyncio.Event(),
            }
            old_secret = os.environ.get('WEBHOOK_SECRET')
            os.environ['WEBHOOK_SECRET'] = 'test-secret'
            try:
                result = await webhook(FakeRequest(app, {'update_id': 7, 'message': {}}))
                self.assertEqual(result.status, 200)
                self.assertEqual(store.get('offset'), '8')
                self.assertTrue(app['persist_event'].is_set())
                checkpoint.save.assert_not_awaited()
            finally:
                if old_secret is None:
                    os.environ.pop('WEBHOOK_SECRET', None)
                else:
                    os.environ['WEBHOOK_SECRET'] = old_secret
                store.db.close()


if __name__ == '__main__':
    unittest.main()
