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

    def make_outbox(self, private=None):
        import sqlite3
        import raffle_delivery
        path = self.store.path.with_name('scanner.db')
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute('CREATE TABLE raffles(id INTEGER PRIMARY KEY,channel,site,raffle_url,raffle_id,first_seen,last_seen,message_count)')
        raffle_delivery.init(db)

        def route(body, categories, event_key):
            added = self.store.enqueue_generated(event_key, body, categories)
            if added:
                self.bot.delivery_ready.set()
            return added

        return raffle_delivery.Outbox(path, AsyncMock(), personal_enqueue=private or route)

    async def test_direct_html_before_group_and_no_echo_even_after_restart(self):
        import feed
        from telethon.extensions.html import parse
        box = self.make_outbox()
        self.store.toggle(2, 'magicdrop')
        self.store.set_banned(2, True)
        self.store.toggle(3, 'dogdrop')
        block = feed.promo_block('MD-TEST-AAAA-3333', 'Neo', 'https://magic-drop.win/case/neo')
        body = feed.magic_post('TELEGRAM', '🍒 A & B', 'https://t.me/test/15', [block])
        await self.start_worker()
        box.enqueue([body])
        await asyncio.wait_for(self.sent.wait(), .5)
        self.bot.api.assert_awaited_once_with('sendMessage', chat_id=1, text=body, parse_mode='HTML',
                                              link_preview_options={'is_disabled': True})
        box.send.assert_not_awaited()
        await box.flush()
        box.send.assert_awaited_once()
        restored = Store(self.store.path)
        self.addCleanup(restored.db.close)
        bot = Bot('fake', restored, -100, [33])
        text = parse(body)[0]
        msg = dict(message_id=91, chat=dict(id=-100, type='supergroup'), text=text)
        msg['from'] = {'id':33}
        await bot.update({'message':msg})
        await bot.update({'edited_message':dict(msg, text=text+'!')})
        self.assertEqual(restored.pending(), [])
        self.assertEqual(restored.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 1)
        # Photo captions must still be copied with their media.
        photo = dict(msg, message_id=92, caption=text+'\n📷 Распознано с картинки', photo=[{}])
        del photo['text']
        await bot.update({'message': photo})
        self.assertEqual(restored.pending()[0]['message_id'], 92)
        self.assertIsNone(restored.pending()[0]['body'])

    async def test_broken_direct_route_leaves_group_and_copy_fallback(self):
        import feed
        from unittest.mock import Mock
        box = self.make_outbox(Mock(side_effect=RuntimeError()))
        box.enqueue([feed.magic_post('TWITCH', 'channel', None, ['🔑 MD-AAAA-BBBB-CCCC'])])
        await box.flush()
        box.send.assert_awaited_once()
        await self.post(44)
        self.assertEqual(self.store.pending()[0]['message_id'], 44)

    async def test_direct_six_in_parallel_with_limit_and_no_duplicate(self):
        import feed
        for uid in range(2, 8):
            self.store.toggle(uid, 'magicdrop')
        box = self.make_outbox()
        release = asyncio.Event()
        six = asyncio.Event()
        async def send(*args, **kwargs):
            if self.bot.api.await_count == 6:
                six.set()
            await release.wait()
        self.bot.api.side_effect = send
        await self.start_worker()
        body = feed.magic_post('TWITCH', 'channel', None, ['🔑 MD-AAAA-BBBB-CCCC'], solved=True)
        box.enqueue([body])
        await asyncio.wait_for(six.wait(), .5)
        self.assertEqual(self.bot.api.await_count, 6)
        self.assertEqual(len({c.kwargs['chat_id'] for c in self.bot.api.await_args_list}), 6)
        self.store.stop(7)
        release.set()
        async with asyncio.timeout(.5):
            while self.store.pending():
                await asyncio.sleep(.005)
        self.assertEqual(self.bot.api.await_count, 6)

    async def test_direct_priority_while_regular_send_is_waiting(self):
        import feed
        release = asyncio.Event()
        promo = asyncio.Event()
        self.store.toggle(2, 'caser')
        async def send(method, **kwargs):
            if kwargs['chat_id'] == 2:
                self.sent.set()
                await release.wait()
            else:
                promo.set()
        self.bot.api.side_effect = send
        self.store.enqueue(-100, 1, {'caser'})
        await self.start_worker()
        await asyncio.wait_for(self.sent.wait(), .5)
        self.make_outbox().enqueue([feed.magic_post('TWITCH', 'channel', None, ['promo'])])
        await asyncio.wait_for(promo.wait(), .5)
        release.set()

    async def test_owner_gets_first_free_slot_and_is_timed_without_user_id(self):
        import feed
        import time
        from types import SimpleNamespace
        from panel_events import Journal
        uid = 987654321
        self.bot.admin = SimpleNamespace(owners={uid})
        for recipient in (2,3,4,5,6,uid):
            self.store.toggle(recipient, 'magicdrop')
        journal = self.app['panel_journal'] = Journal({})
        box = self.make_outbox()
        body = feed.magic_post('TELEGRAM', 'title', 'https://t.me/example/1', ['MD-1111-2222-3333'])
        journal.queued_promo(body, time.monotonic(), 1.5)
        box.enqueue([body])
        with self.assertLogs('halyava', 'INFO') as captured:
            await self.start_worker()
            async with asyncio.timeout(1):
                while self.store.pending():
                    await asyncio.sleep(.01)
        self.assertEqual(self.bot.api.await_args_list[0].kwargs['chat_id'], uid)
        self.assertEqual(self.bot.api.await_count, 7)
        self.assertEqual(sum('owner=True' in line for line in captured.output), 1)
        self.assertNotIn(str(uid), str(captured.output))
        self.assertNotIn('MD-1111', str(captured.output))
