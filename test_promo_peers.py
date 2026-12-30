import sqlite3
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from telethon import types as tl
from telethon.sessions import MemorySession
from telethon.tl.functions.messages import GetPeerDialogsRequest

from panel_events import Journal
from promo_peers import BATCH, PeerProbe, candidates
from recent_dialogs import RecentDialogs
from telegram_runtime import TimedTelegramClient
from test_recent_dialogs import sample, result


def peers(n=1):
    return [tl.InputDialogPeer(tl.InputPeerChannel(101+i, 99)) for i in range(n)]


class PeerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.client.is_connected = Mock(return_value=True)
        self.handler = AsyncMock()
        self.page = result(sample())
        self.client.return_value = self.page
        self.dialogs = RecentDialogs(self.client, {'telegram': 'online'}, lambda c: True,
                                     lambda m: 'MD-' in m.message, self.handler)
        self.dialogs.started = 100
        self.probe = self.dialogs.probe = PeerProbe(peers, self.dialogs.stats)

    def test_only_matching_active_sources_in_priority_order(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE channels(id, name, platform);
            CREATE TABLE source_control(channel_id, sites, paused);
            CREATE TABLE promos(id, platform, channel, code);
            INSERT INTO channels VALUES (3,'u3','TELEGRAM');
            INSERT INTO source_control VALUES (3,'MagicDrop Upgrader',0);
            INSERT INTO promos VALUES (1,'TELEGRAM','t4','MD-TEST'),
                 (2,'TWITCH','t5','MD-TEST'), (3,'TELEGRAM','t6','MD-TEST');
        """)
        cache = {i: tl.Channel(i, 't'+str(i), tl.ChatPhotoEmpty(), None, broadcast=True,
                               access_hash=5, username='u'+str(i)) for i in range(1, 13)}
        cache[7].title = 't6'
        cache[8].left = True
        cache[9].min = True
        cache[10].access_hash = None
        cache[11].broadcast = False
        keys = {'u'+str(i) for i in range(1, 13)}
        history = [dict(site='MagicDrop', kind='Промокоды', source='Telegram',
                        links=['https://t.me/u'+str(i)+'/3']) for i in (2,1,8,9,10,11,12)]
        p = candidates(db, cache, keys, {'u12'}, history, str.lower)
        self.assertEqual([i.peer.channel_id for i in p], [2,1,3,4])
        self.assertTrue(bytes(GetPeerDialogsRequest(p)))

    def test_rotation_has_one_bounded_batch(self):
        probe = PeerProbe(lambda: peers(50), {})
        seen = set()
        for _ in range(5):
            self.assertEqual(len(probe.request().peers), BATCH)
            seen.update(probe.selected)
        self.assertEqual(len(seen), 50)

    async def test_shadow_observes_without_sending_then_activates_on_fresh_promo_win(self):
        with patch('recent_dialogs.time.time', return_value=105):
            await self.dialogs.poll()
            self.handler.assert_not_awaited()
            self.assertIsInstance(self.client.await_args.args[0], GetPeerDialogsRequest)
            self.probe.push(sample(), time.monotonic()+1, True)
            self.assertEqual(self.probe.stats['promo_wins'], 1)
            for _ in range(29):
                await self.dialogs.poll()
            self.assertTrue(self.probe.live)
            self.handler.assert_not_awaited()
            self.client.return_value = result(sample(post=10))
            await self.dialogs.poll()
            await self.dialogs.poll()
            self.handler.assert_awaited_once()
            self.assertEqual(self.handler.await_args.args[0].message.id, 10)
            self.assertEqual(self.client.await_count, 32)

    async def test_one_unrelated_win_or_different_text_cannot_activate(self):
        self.probe.request()
        self.probe.observe(sample(), 1, False, 'peers')
        self.probe.push(sample(), 2, False)
        changed = sample(post=10)
        changed.message = 'new version'
        self.probe.observe(changed, 3, True, 'peers')
        self.probe.push(sample(post=10), 5, True)
        for _ in range(35):
            self.probe.check(self.page)
        self.assertFalse(self.probe.live)
        self.assertEqual(self.probe.stats['paired'], 1)
        self.probe.fallback()
        self.assertEqual(self.probe.trial_pairs, 0)
        self.assertIsNone(self.probe.request())

    async def test_timeout_and_missing_dialog_do_not_trigger_second_rpc(self):
        self.client.side_effect = TimeoutError()
        self.assertGreaterEqual(await self.dialogs.poll(), 30)
        self.client.assert_awaited_once()
        self.client.side_effect = None
        self.client.return_value = result()
        await self.dialogs.poll()
        self.assertEqual(self.client.await_count, 2)
        self.assertEqual(self.probe.stats['mode'], 'fallback')
        self.handler.assert_not_awaited()

    def test_expired_or_forced_shadow_never_dispatches(self):
        probe = PeerProbe(peers, {}, shadow_only=True)
        probe.request()
        probe.observe(sample(), 0, True, 'peers')
        probe.push(sample(), 1, True)
        for _ in range(32):
            probe.check(self.page)
        self.assertFalse(probe.live)
        probe.deadline = time.monotonic()-1
        self.assertIsNone(probe.request())
        self.assertEqual(probe.stats['mode'], 'fallback')
        self.assertEqual(probe.trial_promos, 0)

    def test_several_partial_responses_trigger_fallback(self):
        probe = PeerProbe(lambda: peers(2), {})
        for _ in range(3):
            self.assertIsNotNone(probe.request())
            self.assertFalse(probe.check(self.page))
        self.assertIsNone(probe.request())
        self.assertEqual(probe.stats['partial'], 3)

    def test_several_wins_on_matching_publications_are_needed(self):
        self.probe.request()
        for i in range(5):
            msg = sample(post=i+1)
            self.probe.observe(msg, 1, False, 'peers')
            self.probe.push(msg, 2 if i<3 else 0, False)
        for _ in range(29):
            self.probe.check(self.page)
        self.assertFalse(self.probe.live)
        self.probe.check(self.page)
        self.assertTrue(self.probe.live)

    async def test_old_message_fresh_edit_no_replay_or_calibration(self):
        self.client.return_value = result(sample(stamp=10, edit_date=sample().date))
        with patch('recent_dialogs.time.time', return_value=105):
            await self.dialogs.poll()
        self.assertFalse(self.probe.seen)
        self.handler.assert_not_awaited()

    async def test_transport_observer_preserves_original_queue(self):
        client = TimedTelegramClient(MemorySession(), 1, 'test')
        self.addCleanup(client.session.close)
        update = tl.UpdateNewChannelMessage(sample(), 1, 1)
        obj = tl.Updates([update], [], [], sample().date, 1)
        await client._sender._handle_update(NS(obj=obj, msg_id=123 << 32))
        self.assertIs(client._updates_queue.get_nowait(), obj)
        self.assertEqual(update.message._scanner_ingress[2], 123)
        await client._sender._handle_update(NS(obj=obj))
        self.assertIs(client._updates_queue.get_nowait(), obj)

    def test_edit_during_delivery_does_not_reset_first_clock(self):
        journal = Journal({'panel_controls': NS(settings={'alerts': False})})
        origin = 'https://t.me/test/100'
        body = 'MagicDrop · Промокоды Telegram ' + origin
        journal.received(origin, 10, 4)
        journal.queued_promo(body, 10, 4)
        journal.received(origin, 10.1, 1.1)
        journal.queued_promo(body+'!', 10.1, 1.1)
        with patch('panel_events.time.monotonic', return_value=11):
            journal.record(body, 'Группа', 'Отправлено', 10.2)
            journal.record(body+'!', 'Группа', 'Отправлено', 10.3)
        self.assertEqual([e['seconds'] for e in journal.events], [2, 5])
        self.assertNotIn(body, str(journal.promo_timings))
