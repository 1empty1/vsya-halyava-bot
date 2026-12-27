import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from telethon.extensions.html import parse

from bot import Store, Bot, classify
from harry_monitor import BASELINE, HarryMonitor, SiteError, enable_owner_once, message
from raffle_delivery import Outbox, init, put
from test_youtube_monitor import UP


def sample(code, status='active'):
    return dict(id=code, status=status, organizer={'name': 'Name & <b>'},
                prize={'name': '★ Test <skin>', 'price': '199.00'}, endMode='manual',
                depositThreshold='50.00', participantsCount=3)


class HarryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'scanner.db'
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE raffles(id INTEGER PRIMARY KEY,channel,site,raffle_url,
                          raffle_id,first_seen,last_seen,message_count DEFAULT 1)""")
        init(self.db)
        self.store = Store(path.with_name('bot.db'))
        self.addCleanup(self.store.db.close)
        self.store.toggle(1, 'harrydropper')
        self.store.toggle(2, 'caser')
        self.store.toggle(3, 'harrydropper')
        self.store.set_banned(3, True)
        self.send = AsyncMock()
        self.save = AsyncMock()
        self.queue = Outbox(path, self.send, self.save,
                            personal_enqueue=lambda b,c,k: self.store.enqueue_generated(k,b,c))
        self.rows = {}
        self.anchor = BASELINE
        self.monitor = self.make_monitor()
        sleep = patch('harry_monitor.asyncio.sleep', new_callable=AsyncMock)
        sleep.start()
        self.addCleanup(sleep.stop)

    def make_monitor(self):
        m = HarryMonitor(self.db, MagicMock(), self.queue, self.save, {})
        m.get = AsyncMock(side_effect=lambda i=None: self.anchor if i is None else self.rows.get(i))
        return m

    def test_owner_once_and_no_other_changes(self):
        self.assertFalse(enable_owner_once(self.store, {1,2}))
        self.assertTrue(enable_owner_once(self.store, {2}))
        self.assertEqual(self.store.preferences(2), {'caser','harrydropper'})
        self.store.toggle(2, 'harrydropper')
        self.assertFalse(enable_owner_once(self.store, {2}))
        self.assertEqual(self.store.preferences(2), {'caser'})

    def test_stopped_owner_remains_stopped(self):
        self.store.stop(2)
        self.assertFalse(enable_owner_once(self.store, {2}))
        self.assertEqual(self.store.preferences(2),set())

    async def test_missing_ids_and_cross_source_dedup_after_restart(self):
        code = BASELINE + 3
        self.rows.update({BASELINE:sample(BASELINE), code:sample(code), code+1:sample(code+1,'succeeded')})
        await self.monitor.check_once()
        self.assertEqual(self.monitor.cursor, code+1)
        again = self.make_monitor()
        await again.check_once()
        self.assertEqual(again.cursor, code+1)
        self.assertEqual(self.queue.raffles(f'https://harrydropper.io/giveaway/{code}?from=test',
                                             'KICK','user',[]),0)
        await self.queue.flush()
        self.send.assert_not_awaited()
        self.save.assert_awaited_once()
        row, = self.store.pending()
        self.assertEqual(row['user_id'], 1)
        self.assertIn('Name &amp; &lt;b&gt;', row['body'])
        self.assertEqual(classify(parse(row['body'])[0]), {'harrydropper'})
        bot = Bot('test',self.store,-123,[1])
        bot.api = AsyncMock()
        await bot.send_delivery(row)
        self.assertEqual(bot.api.await_args.kwargs['chat_id'],1)
        self.assertEqual(bot.api.await_args.args[0],'sendMessage')

    async def test_mixed_sources_and_overlap(self):
        code = BASELINE+2
        url = f'https://harrydropper.io/giveaway/{code}'
        self.queue.raffles(url+' '+UP,'TELEGRAM','test',[])
        self.rows[code] = sample(code)
        await self.monitor.check_once()
        self.rows[code-1] = sample(code-1)
        await self.monitor.check_once()
        await self.queue.flush()
        self.send.assert_awaited_once()
        self.assertNotIn('harrydropper', self.send.await_args.args[0].lower())
        self.assertEqual(len(self.store.pending()),2)

    async def test_retry_rolls_back_reservation(self):
        code = BASELINE+1
        self.rows[code] = sample(code)
        with patch.object(self.queue, 'personal_enqueue', side_effect=OSError()):
            with self.assertRaises(OSError):
                await self.monitor.check_once()
        self.assertEqual(self.monitor.cursor, BASELINE)
        self.assertFalse(self.db.execute('SELECT * FROM yt_raffles').fetchall())
        await self.monitor.check_once()
        self.assertEqual(len(self.store.pending()),1)

    async def test_gap_catchup_and_late_arrival(self):
        self.anchor = BASELINE+40
        self.rows[self.anchor+1] = sample(self.anchor+1)
        self.assertTrue(await self.monitor.check_once())
        self.assertFalse(await self.monitor.check_once())
        self.assertEqual(len(self.store.pending()),1)
        self.assertEqual(self.monitor.cursor,self.anchor+1)

    async def test_predeploy_queue_never_goes_public(self):
        with self.db:
            put(self.db, message(sample(BASELINE+1)))
        await self.queue.flush()
        self.send.assert_not_awaited()
        self.assertEqual(len(self.store.pending()),1)

    async def test_http_contract_and_limits(self):
        m = HarryMonitor(self.db, MagicMock(), self.queue, self.save, {})
        r = m.session.get.return_value.__aenter__.return_value
        r.status = 404
        r.json = AsyncMock(return_value={'error':'raffle_not_found'})
        self.assertIsNone(await m.get(123))
        r.json.return_value = {}
        with self.assertRaises(SiteError):
            await m.get(123)
        r.status = 429
        r.headers = {'Retry-After':'123'}
        with self.assertRaises(SiteError) as e:
            await m.get(123)
        self.assertEqual(e.exception.delay,123)
        r.status = 200
        r.json.return_value = {'status':True,'data':{'raffle':sample(124)}}
        with self.assertRaises(SiteError):
            await m.get(123)
        self.assertEqual(await m.get(124),sample(124))
        r.json.return_value = {'status':True,'data':{'raffles':[{'id':100},{'id':200}]}}
        self.assertEqual(await m.get(),200)
