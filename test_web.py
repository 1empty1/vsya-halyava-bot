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
