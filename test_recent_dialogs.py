import ast
import asyncio
import importlib.util
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from telethon import types as tl

from panel_events import Journal
from recent_dialogs import RecentDialogs, PAGE_SIZE
from telegram_runtime import ChatResolver


def sample(cid=101, post=9, stamp=103, **kwargs):
    return tl.Message(id=post, date=datetime.fromtimestamp(stamp, timezone.utc),
                      peer_id=tl.PeerChannel(cid), message='MD-ABCD-1234-TEST', **kwargs)


def result(*messages):
    return NS(chats=[NS(id=m.peer_id.channel_id, broadcast=True, title='Test', username='source')
                     for m in messages],
              dialogs=[NS(peer=m.peer_id, top_message=m.id, folder_id=1) for m in messages],
              messages=list(messages))


class DialogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.client.is_connected = Mock(return_value=True)
        self.handler = AsyncMock()
        self.check = RecentDialogs(self.client, {'telegram':'online'}, lambda c: c.id != 404,
                                   lambda m: 'MD-' in m.message, self.handler)
        self.check.started = 100

    async def test_only_new_configured_channel_tops(self):
        page = result(sample(), sample(102), sample(103, stamp=99), sample(104, out=True),
                      sample(105), sample(404), sample(106), sample(107), sample(108))
        page.chats[4].broadcast = False
        page.dialogs[6].top_message += 1
        page.chats[7].left = True
        page.messages[8].message = 'unrelated'
        page.messages.append(NS(peer_id=tl.PeerUser(101)))
        await self.check.process(page, 105)
        await self.check.process(page, 108)
        self.assertEqual({c.args[0].chat_id for c in self.handler.await_args_list},
                         {-1000000000101, -1000000000102})
        self.assertEqual(self.handler.await_count, 2)
        self.assertTrue(self.handler.await_args.args[0].from_dialogs)
        await self.check.process(result(sample(post=10, stamp=101)), 122)
        self.assertEqual(self.handler.await_count, 2)
        self.assertFalse(self.check.recent)

    async def test_no_pagination_and_bounded_frequency(self):
        self.client.return_value = result()
        for _ in range(30):
            await self.check.poll()
        self.assertEqual(self.client.await_count, 30)
        self.assertEqual(self.check.interval, 5)
        request = self.client.await_args.args[0]
        self.assertIsNone(request.folder_id)
        self.assertEqual(request.limit, PAGE_SIZE)
        self.assertFalse(request.exclude_pinned)
        self.assertTrue(bytes(request))
        self.check.status['telegram'] = 'reconnecting'
        await self.check.poll()
        self.assertEqual(self.client.await_count, 30)

    async def test_flood_wait_timeout_cancellation(self):
        exc = RuntimeError()
        exc.seconds = 90
        self.client.side_effect = [exc, TimeoutError(), asyncio.CancelledError()]
        self.assertGreater(await self.check.poll(), 90)
        self.assertGreaterEqual(await self.check.poll(), 60)
        self.assertEqual(self.check.stats['errors'], 2)
        self.assertEqual(self.check.stats['flood'], 1)
        with self.assertRaises(asyncio.CancelledError):
            await self.check.poll()

    async def test_timeout_prevents_rapid_return_to_rate_limited_cadence(self):
        self.client.side_effect = TimeoutError()
        await self.check.poll()
        self.client.side_effect = None
        self.client.return_value = result()
        for _ in range(60):
            await self.check.poll()
        self.assertEqual(self.check.interval, 7)
        self.check.recover_at = 0
        for _ in range(30):
            await self.check.poll()
        self.assertEqual(self.check.interval, 5)

    async def test_reconnect_cancels_request_but_not_polling(self):
        # Telethon disconnect cancels an outstanding RPC future directly.
        rpc = asyncio.get_running_loop().create_future()
        rpc.cancel()

        async def request(_):
            if self.client.await_count == 1:
                return await rpc
            return result(sample())

        self.client.side_effect = request
        with patch('recent_dialogs.time.time', return_value=105), patch(
                'recent_dialogs.asyncio.sleep', side_effect=[None, asyncio.CancelledError]):
            with self.assertRaises(asyncio.CancelledError):
                await self.check.run()
        self.handler.assert_awaited_once()
        self.assertEqual(self.check.stats['ok'], 1)
        self.assertEqual(self.check.stats['interrupted'], 1)
        self.assertIsNone(self.check.stats['last_error'])

    async def test_shutdown_stops_a_live_rpc(self):
        started = asyncio.Event()

        async def request(_):
            started.set()
            await asyncio.Future()

        self.client.side_effect = request
        task = asyncio.create_task(self.check.run())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1)
        self.assertIn(task, done)
        self.assertTrue(task.cancelled())
        self.client.assert_awaited_once()

    def test_preserve_first_arrival_but_allow_edits(self):
        journal = Journal({})
        journal.received('link', 10, 1)
        journal.received('link', 14, 5)
        self.assertEqual(journal.incoming['link'], (10, 1))
        journal.received('link', 15, 1)
        self.assertEqual(journal.incoming['link'], (15, 1))

    async def test_push_and_dialog_race_use_same_real_promo_handler(self):
        path = Path(__file__).with_name('scanner_cloud.py')
        spec = importlib.util.spec_from_file_location('dialogs_test', path)
        scanner = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, TWITCH_TOKEN='oauth:test', TG_API_ID='1', TG_API_HASH='test',
                        TG_FORWARD_GROUP='-1001234', VK_TOKEN='test'):
            spec.loader.exec_module(scanner)
        # Bind the scanner's nested callbacks without starting any network readers.
        tree = ast.parse(path.read_text(encoding='utf8'))
        callbacks = [n for n in ast.walk(tree) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))
                     and n.name in ('tg_handler','dialog_promo')]
        for fn in callbacks:
            fn.decorator_list = []
        for first in ('dialogs', 'push'):
            outbox, photos = Mock(), Mock()
            outbox.raffles.return_value = photos.enqueue.return_value = False
            ns = dict(vars(scanner), SEEN_PROMOS=set(), save_promo=Mock(), notify_promo=Mock(),
                      source_keys=lambda: {'source'}, chat_resolver=ChatResolver(), controls=None,
                      register_referral_urls=Mock(), telegram_buttons=lambda m: '', timing_log=Mock(),
                      magic_giveaways=Mock(), dogdrop_giveaways=Mock(), photo_promos=photos,
                      msg_queue=Mock(), journal=Journal({}), outbox=outbox, wake_comment_watchers=Mock())
            exec(compile(ast.Module(body=callbacks, type_ignores=[]), str(path), 'exec'), ns)
            other = sample(post=7)
            other.message = '🔑 Промокод 2356C77FBA https://magic-drop.win/giveaway/user/test'
            self.assertFalse(ns['dialog_promo'](other))
            page = result(sample())
            page.chats[0].username = 'givalox'
            page.messages[0].message += '\n🔑 2356C77FBA'
            ns['source_keys'] = lambda: {'givalox'}
            event = NS(chat=page.chats[0], chat_id=-1000000000101, message=page.messages[0])
            self.check.handler, self.check.matches = ns['tg_handler'], ns['dialog_promo']
            self.check.recent.clear()
            calls = {'dialogs': self.check.process(page, 105), 'push': ns['tg_handler'](event)}
            await calls[first]
            self.assertIn('MD-ABCD-1234-TEST', ns['SEEN_PROMOS'])
            if first == 'dialogs':
                self.assertNotIn('2356C77FBA', ns['SEEN_PROMOS'])
                outbox.enqueue.assert_called_once()
            await calls['dialogs' if first == 'push' else 'push']
            self.assertEqual(outbox.enqueue.call_count, 2)
            self.assertEqual(sum('MD-ABCD-1234-TEST' in call.args[0][0]
                                 for call in outbox.enqueue.call_args_list), 1)
            self.assertEqual(ns['save_promo'].call_count, 2)
            photos.enqueue.assert_called_once()
            outbox.raffles.assert_called_once()
            ns['controls'] = NS(paused_telegram={'givalox'})
            paused = result(sample(post=10))
            paused.chats[0].username = 'givalox'
            paused.messages[0].message = 'MD-1111-2222-3333'
            await self.check.process(paused, 105)
            self.assertEqual(outbox.enqueue.call_count, 2)

            ns['source_keys'] = lambda: {'source'}
            caption = result(sample(post=11, media=tl.MessageMediaPhoto()))
            msg = caption.messages[0]
            msg.message = 'Neo MD-A123-B123-C123'
            msg.entities = [tl.MessageEntityTextUrl(0, 3, 'https://magic-drop.win/case/neo')]
            push = NS(chat=caption.chats[0], chat_id=event.chat_id, message=msg)
            await asyncio.gather(self.check.process(caption, 105), ns['tg_handler'](push))
            self.assertEqual(outbox.enqueue.call_count, 3)
            body = outbox.enqueue.call_args.args[0][0]
            self.assertIn('MD-A123-B123-C123', body)
            self.assertIn('https://magic-drop.win/case/neo', body)
            self.assertEqual(photos.enqueue.call_count, 2)
