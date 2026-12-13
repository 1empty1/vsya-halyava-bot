import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import APIError, Bot, Store
from test_web import FakeRequest
from web import deliver, webhook


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 'bot.db')
        self.addCleanup(self.store.db.close)
        self.store.toggle(1, 'magicdrop')
        self.bot = Bot('fake', self.store, -100, [33])
        self.app = dict(bot=self.bot, store=self.store, lock=asyncio.Lock(),
                        persist_event=asyncio.Event(), healthy=True)
        self.sent = asyncio.Event()
        self.bot.api = AsyncMock(side_effect=lambda *a, **kw: self.sent.set())

    async def start_worker(self):
        task = asyncio.create_task(deliver(self.app))

        async def stop_worker():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop_worker)
        await asyncio.sleep(.01)

    async def post(self, mid):
        request = FakeRequest(self.app, {'update_id': mid, 'message': {
            'message_id': mid, 'from': {'id': 33}, 'chat': {'id': -100, 'type': 'supergroup'},
            'text': '🪄 MagicDrop · Промокоды\n🔑 MD-AAAA-BBBB-CCCC'}})
        with patch.dict(os.environ, WEBHOOK_SECRET='test-secret'):
            self.assertEqual((await webhook(request)).status, 200)

    async def test_idle_worker_wakes_and_ignores_replay(self):
        await self.start_worker()
        await self.post(5)
        await asyncio.wait_for(self.sent.wait(), .5)
        await self.post(5)
        self.bot.api.assert_awaited_once_with('copyMessage', chat_id=1, from_chat_id=-100, message_id=5)
        self.assertFalse(self.store.pending())

    async def test_slow_telegram_does_not_block_next_webhook_or_stop(self):
        self.store.toggle(2, 'magicdrop')
        release = asyncio.Event()
        second = asyncio.Event()

        async def slow(method, **kwargs):
            if kwargs['message_id'] == 1:
                self.sent.set()
                await release.wait()
            else:
                second.set()

        self.bot.api.side_effect = slow
        await self.start_worker()
        await self.post(1)
        await asyncio.wait_for(self.sent.wait(), .5)
        await asyncio.wait_for(self.post(2), .5)
        self.store.stop(2)
        self.store.toggle(2, 'magicdrop')
        release.set()
        await asyncio.wait_for(second.wait(), .5)
        self.assertEqual([c.kwargs['chat_id'] for c in self.bot.api.await_args_list], [1, 1])
        self.assertFalse(self.store.pending())

    async def test_backlog_does_not_wait_between_batches(self):
        for mid in range(12):
            self.store.enqueue(-100, mid, {'magicdrop'})
        with patch('web.SEND_INTERVAL', .001):
            await self.start_worker()
            async with asyncio.timeout(.5):
                while self.store.pending():
                    await asyncio.sleep(.01)
        self.assertEqual(self.bot.api.await_count, 12)

    async def test_fallback_finds_rows_without_notification(self):
        with patch('web.DELIVERY_FALLBACK', .05):
            await self.start_worker()
            self.store.enqueue(-100, 1, {'magicdrop'})
            await asyncio.wait_for(self.sent.wait(), .5)
        self.bot.api.assert_awaited_once()

    async def test_rate_limit_survives_new_arrivals(self):
        async def limited(*args, **kwargs):
            self.sent.set()
            raise APIError({'error_code':429, 'parameters':{'retry_after':5}})
        self.bot.api.side_effect = limited
        await self.start_worker()
        await self.post(1)
        await asyncio.wait_for(self.sent.wait(), .5)
        await self.post(2)
        await asyncio.sleep(.2)
        self.bot.api.assert_awaited_once()
        self.assertEqual([r['message_id'] for r in self.store.pending()], [2])
