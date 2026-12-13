import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import dashboard
from admin import Admin
from bot import Bot, Store
from magic_giveaways import GiveawayQueue
from scanner_stats import MSK, record, start, summary


class PanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(Path(directory.name)/'bot.db')
        self.addCleanup(store.db.close)
        self.scan = Store(Path(directory.name)/'scanner.db')
        self.db = self.scan.db
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE channels(name TEXT, platform TEXT)')
        self.db.executemany("INSERT INTO channels VALUES(?,'TWITCH')",
                            [(name,) for name in dashboard.BRANDS['BetBoom'][:12]])
        start(self.db)
        self.db.commit()
        self.bot = Bot('fake', store, -100, [1])
        self.bot.api = AsyncMock()
        self.bot.admin = Admin(self.bot, {'scanner_store':self.scan,'scanner_status':{
            'twitch_missing_live':['a<b'], 'twitch_live_total':3, 'twitch_live_joined':2}}, {1})

    async def click(self, key, user=1):
        await self.bot.update({'callback_query':{'id':'test','data':'adm:'+key,'from':{'id':user},
            'message':{'message_id':4, 'chat':{'id':user,'type':'private'}}}})
        return self.bot.api.call_args.kwargs

    async def test_screens(self):
        for screen in dashboard.SCREENS:
            result = await self.click(screen)
            self.assertEqual(result['message_id'], 4)
            self.assertEqual(result['parse_mode'], 'HTML')
            for row in result['reply_markup']['inline_keyboard']:
                for button in row:
                    self.assertLessEqual(len(button['callback_data'].encode()),64)
        self.assertIn('a&lt;b', (await self.click('diag'))['text'])
        self.assertIn('2 / 2', str(await self.click('brand:BetBoom:1')))
        self.assertNotIn('📡 Источники', (await self.click('view:1'))['text'])
        self.assertIn('📡 Источники', (await self.click('view:0'))['text'])

    async def test_unauthorized(self):
        self.assertTrue((await self.click('stats',2))['show_alert'])
        self.assertEqual(self.bot.api.await_count,1)

    def test_rollover(self):
        now = datetime.now(MSK)
        record(self.db,'promo','TWITCH',2,now)
        tomorrow = now + timedelta(days=1)
        start(self.db,tomorrow)
        self.assertEqual(summary(self.db,now.date())['promo']['TWITCH'],2)
        self.assertEqual(summary(self.db,tomorrow.date()),{})
        self.assertIsNone(summary(self.db,now.date()-timedelta(days=1)))

    def test_cross_source_repeats(self):
        queue = GiveawayQueue(self.scan.path)
        for platform in ('TWITCH','TELEGRAM'):
            queue.enqueue('https://magic-drop.win/giveaway/marklinck/8202cf',platform,'test')
        data = summary(self.db,datetime.now(MSK).date())
        self.assertEqual(data['raffle']['magic'],1)
        self.assertEqual(data['repeat']['magic'],1)
