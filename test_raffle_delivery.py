import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import raffle_delivery as delivery
import youtube_monitor as yt
from test_youtube_monitor import xml, page, CA, UP


class GroupDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'test.db'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE raffles(id INTEGER PRIMARY KEY,channel,site,raffle_url,
                          raffle_id,first_seen,last_seen,message_count DEFAULT 1)""")
        delivery.init(self.db)
        self.send = AsyncMock()
        self.save = AsyncMock()
        self.queue = delivery.Outbox(self.path, self.send, self.save)

    async def test_cross_platform_and_domain(self):
        q = self.queue
        self.assertEqual(q.raffles(UP+' '+CA, 'TWITCH', 'one', []), 2)
        direct = 'https://raffles.caser.one/r/9vdumk?src=tg'
        self.assertEqual(q.raffles(direct+' '+UP.replace('vip','best'), 'TELEGRAM', 'two', []), 0)
        self.assertEqual(q.raffles(CA.replace('9VDUMK','OTHERA'), 'TELEGRAM', 'two', []), 1)
        self.assertEqual(q.raffles(CA.replace('caser.gg','upgrader.best'), 'TWITCH', 'one', []), 1)
        await asyncio.gather(q.flush(), q.flush())
        self.assertEqual(self.send.await_count, 3)
        self.assertTrue(any(CA in a.args[0] and UP in a.args[0] for a in self.send.await_args_list))
        self.assertFalse(list(delivery.links('https://raffles.caser.gg/r/ https://evilraffles.upgrader.best/foo')))

    def test_pages_fixed_window(self):
        q = self.queue
        for stamp, expected in [('10:00:00',1), ('13:59:59',0), ('14:00:00',1)]:
            with patch.object(delivery.time, 'strftime', return_value='2026-12-16 '+stamp):
                self.assertEqual(q.raffles('raffles.caser.one/wise','TELEGRAM',stamp,[]), expected)
        self.assertEqual(q.raffles(CA,'TWITCH','wise',[]),1)

    def test_disabled_sites_bypass_group_to_personal_callback(self):
        personal = []
        q = delivery.Outbox(self.path, self.send, self.save,
                            group_enabled=lambda site: False if site in {'upgrader', 'caser', 'betboom'} else True,
                            personal_enqueue=lambda body, categories, key: personal.append((body, categories, key)))
        self.assertEqual(q.raffles(UP + ' ' + CA, 'TWITCH', 'one', []), 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM group_outbox').fetchone()[0], 0)
        self.assertEqual(len(personal), 1)
        self.assertEqual(personal[0][1], {'upgrader', 'caser'})

    async def test_restart_same_token_and_unblocked_other_message(self):
        self.send.side_effect = [TimeoutError(), None]
        self.queue.raffles('', 'TWITCH', 'foo', [('betboom_xyz','https://betboom.ru/freestream/xyz')])
        await self.queue.flush()
        self.assertEqual(self.queue.status['group_pending'], 1)
        self.queue.raffles(CA, 'TELEGRAM', 'bar', [])
        await self.queue.flush()
        self.assertIn(CA, self.send.await_args.args[0])
        with self.db:
            self.db.execute('UPDATE group_outbox SET due=0')
        retry = delivery.Outbox(self.path, AsyncMock(), self.save)
        await retry.flush()
        self.assertEqual(retry.send.await_args, self.send.await_args_list[0])
        self.assertEqual(retry.status['group_pending'], 0)

    async def test_snapshot_error_keeps_queue(self):
        self.queue.raffles(CA, 'TWITCH','foo',[])
        self.save.side_effect = OSError()
        with self.assertRaises(OSError):
            await self.queue.flush()
        self.send.assert_not_awaited()
        self.save.side_effect = None
        await self.queue.flush()
        self.send.assert_awaited_once()

    def test_migrate_historical_raffles(self):
        with self.db:
            self.db.execute('DROP TABLE raffle_history_migrated')
            self.db.execute("INSERT INTO raffles(site,raffle_url) VALUES('caser',?)", (CA,))
        delivery.init(self.db)
        delivery.init(self.db)
        self.assertEqual(self.queue.raffles(CA,'TWITCH','new',[]),0)

    async def test_youtube_first_and_last(self):
        monitor = yt.Monitor(self.db,None,None,self.save,{'telegram':'online'},outbox=self.queue)
        monitor.start -= 300
        self.queue.raffles(CA,'TELEGRAM','foo',[])
        monitor.read = AsyncMock(side_effect=[(xml(CA+' '+UP),{}),(page(),{})])
        await monitor.scan('test','user')
        await monitor.deliver()
        self.assertEqual(self.queue.raffles(UP,'TWITCH','bar',[]),0)
        await self.queue.flush()
        self.assertEqual(self.send.await_count,2)
        self.assertEqual(dict(self.db.execute('SELECT site,state FROM yt_raffles')),
                         {'upgrader':'sent','caser':'external'})

    async def test_youtube_retry_only_failed_and_backoff(self):
        monitor = yt.Monitor(self.db,None,None,self.save,{})
        monitor.scan = AsyncMock(side_effect=[TimeoutError(),None,TimeoutError(),None])
        with patch.object(yt,'CHANNELS',{'bad':'A','ok':'B'}), patch.object(yt.asyncio,'sleep',new=AsyncMock()):
            await monitor.cycle()
            self.assertEqual(set(monitor.retry),{'bad'})
            ticks = [0]
            def advance(t):
                ticks[0] += t
            monitor.retry['bad'] = (1,30)
            with patch.object(yt, 'time') as clock, patch.object(yt.asyncio,'sleep',side_effect=advance):
                clock.monotonic.side_effect = lambda: ticks[0]
                await monitor.retry_failed(300)
            self.assertGreaterEqual(ticks[0],90)
            self.assertEqual(monitor.retry,{})
            self.assertEqual([call.args[0] for call in monitor.scan.await_args_list],['bad','ok','bad','bad'])

    async def test_youtube_service_outage_is_bounded(self):
        monitor = yt.Monitor(self.db,None,None,self.save,{})
        monitor.scan = AsyncMock(side_effect=TimeoutError())
        with patch.object(yt,'CHANNELS',{'x':'A','y':'B','z':'C'}), patch.object(yt.asyncio,'sleep',new=AsyncMock()):
            await monitor.cycle()
            monitor.retry = {uid:(1,0) for uid in monitor.retry}
            await monitor.retry_failed(yt.time.monotonic()+600)
            self.assertEqual(monitor.scan.await_count, 6)
            self.assertEqual(len(monitor.retry), 3)

    async def test_youtube_rate_limit_pauses_all_channels(self):
        monitor = yt.Monitor(self.db,None,None,self.save,{})
        error = RuntimeError()
        error.status, error.headers = 429, {'Retry-After':'720'}
        monitor.scan = AsyncMock(side_effect=error)
        with patch.object(yt,'CHANNELS',{'x':'A','y':'B'}), patch.object(yt.asyncio,'sleep',new=AsyncMock()):
            await monitor.cycle()
            self.assertGreater(monitor.pause_until, yt.time.monotonic()+719)
            monitor.scan.assert_awaited_once()

    async def test_telegram_rpc_preserves_link_and_token(self):
        client = AsyncMock()
        client.get_input_entity.return_value = 'group'
        await delivery.telegram_send(client, -1, '<b>test</b> <a href="'+CA+'">link</a>', 55)
        request = client.await_args.args[0]
        self.assertEqual(request.random_id,55)
        self.assertEqual(request.entities[-1].url,CA)
