import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import dashboard
import partner_catalog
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

    async def test_youtube_status(self):
        status = self.bot.admin.app['scanner_status']
        self.assertIn('Нет данных сканера', (await self.click('sources'))['text'])
        status.update(youtube_channels=157, youtube_interval=600, youtube_scan={'ok': 25, 'failed': 0})
        text = (await self.click('sources'))['text']
        self.assertIn('25 из 157', text)
        self.assertIn('10 мин', text)
        self.assertIn('YouTube  <b>157</b>', (await self.click('home'))['text'])
        status.update(youtube_last_scan={'ok': 150, 'failed': 1}, youtube_checked_at=1797296467)
        for screen in ('sources', 'diag'):
            text = (await self.click(screen))['text']
            self.assertIn('150 из 157', text)
            self.assertIn('Ошибок · 1', text)
            self.assertIn('Не проверено · 6', text)
        status['youtube_scan'] = status['youtube_last_scan'] = {'ok': 157, 'failed': 0}
        text = (await self.click('sources'))['text']
        self.assertIn('157 из 157', text)
        self.assertNotIn('Проверено сейчас', text)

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

    async def test_partner_groups(self):
        self.db.executemany("INSERT INTO channels VALUES(?,'TWITCH')",
                            [(f'new_{i:02}',) for i in range(11)] + [(' #NEW_00 ',)])
        self.db.execute("INSERT INTO channels VALUES('other','TELEGRAM')")
        menu = await self.click('partners')
        self.assertIn('Всего в сканере — <b>23</b>', menu['text'])
        self.assertIn('Без категории · 11', str(menu))
        self.assertNotIn('SkinBoost', str(menu))
        page = await self.click('brand:unknown:1')
        self.assertIn('new_10', page['text'])
        self.assertIn('adm:brand:unknown:1', str(page['reply_markup']))
        self.db.execute("DELETE FROM channels WHERE name='new_10'")
        self.assertIn('Без категории · 10', str(await self.click('partners')))

    async def test_partner_refresh(self):
        self.db.execute("DELETE FROM channels")
        self.db.execute("INSERT INTO channels VALUES('fresh','TWITCH')")
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        user = {'login':'Fresh', 'description':'upg.gg/x https://caser.gg.fake.com',
                'panels':[{'linkURL':'https://www.caser.one/test'}]}
        response.json.return_value = [{'data':{'user':user}}]
        await partner_catalog.refresh(self.db, session)
        await partner_catalog.refresh(self.db, session)
        session.post.assert_called_once()
        self.db.execute('UPDATE partner_profiles SET checked=0')
        response.json.return_value = [{'errors':[{}]}]
        await partner_catalog.refresh(self.db, session)
        groups = partner_catalog.catalog(self.db)
        self.assertEqual(groups['Upgrader'], ['fresh'])
        self.assertEqual(groups['Caser'], ['fresh'])
        self.assertEqual(groups['unknown'], [])
        self.assertIn('С известными сайтами — <b>1</b>', (await self.click('partners'))['text'])
        self.assertEqual(partner_catalog.classify({'description':'caser.gg.fake.com skinboost.gg'}), set())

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
