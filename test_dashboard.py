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

    async def test_kick_diagnostics_per_chat(self):
        self.bot.admin.app['scanner_status'].update(
            kick='partial', kick_channels={'helin139ban': 'online', 'nem3c': 'retrying'})
        text = (await self.click('diag'))['text']
        self.assertIn('helin139ban · в сети', text)
        self.assertIn('nem3c · повтор подключения', text)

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


    def prepare_wheels(self):
        from referral_poller import ReferralPoller
        self.db.execute('CREATE TABLE raffles(site,raffle_id,raffle_url,channel,first_seen,last_seen)')
        self.db.commit()
        poller = ReferralPoller(self.scan.path, None, None)
        poller.initialize()
        poller.register_url("https://raffles.caser.new/examplemissing")
        self.db.execute("UPDATE referral_targets SET fail_count=3,last_error='HTTP 404' WHERE kind='wheel' AND slug='examplemissing'")
        self.db.commit()
        self.bot.admin.app['scanner_status']['referrals'] = {
            'finished_at': 1797296467, 'seconds': 201, 'checked': 202, 'total': 202,
            'active': {'csr': {'code': 'AB1234', 'title': '<Knife>'}}}

    async def test_explicit_profile_add_can_restore_retired_address(self):
        import monitor_panel
        from referral_poller import ReferralPoller
        self.prepare_wheels()
        self.assertFalse(self.db.execute("SELECT 1 FROM referral_targets WHERE slug='sheva'").fetchone())
        monitor_panel.add_profile(self.db, 'https://raffles.caser.gg/sheva')
        ReferralPoller(self.scan.path,None,None).initialize()
        self.assertEqual(self.db.execute("SELECT count(*) FROM referral_targets WHERE slug='sheva'").fetchone()[0], 2)

    async def test_wheel_controls_are_owner_only_and_keep_tickets(self):
        self.prepare_wheels()
        result = await self.click('wheels:errors:0')
        self.assertIn('examplemissing', str(result))
        self.assertIn('404', result['text'])
        self.assertIn('examplemissing', (await self.click('failures:0'))['text'])
        self.assertIn('Caser', (await self.click('sites'))['text'])
        self.assertIn('активных 1', (await self.click('home'))['text'])
        self.assertIn('&lt;Knife&gt;', (await self.click('wheels:active:0'))['text'])
        key = self.db.execute("SELECT id FROM referral_targets WHERE kind='wheel' AND slug='examplemissing'").fetchone()[0]
        self.assertTrue((await self.click(f'wheelset:{key}:0', 2))['show_alert'])
        await self.click(f'wheelset:{key}:0')
        await self.click(f'wheelset:{key}:0')
        self.assertEqual(dict(self.db.execute("SELECT kind,enabled FROM referral_targets WHERE slug='examplemissing'")),
                         {'profile': 1, 'wheel': 0})
        self.assertIn('examplemissing', str(await self.click('wheels:paused:0')))
        await self.click(f'wheelset:{key}:1')
        self.assertEqual(self.db.execute("SELECT enabled FROM referral_targets WHERE id=?", (key,)).fetchone()[0], 1)

    async def test_add_caser_profile_and_search(self):
        self.prepare_wheels()
        async def send(value):
            await self.bot.update({'message':{'message_id':8,'from':{'id':1},'chat':{'id':1,'type':'private'},'text':value}})
        await self.click('caseradd')
        await send('https://evil.example/csr')
        self.assertNotIn('evil', str(self.bot.api.call_args))
        await self.click('caseradd')
        await send('https://raffles.caser.gg/newhost/r/ABC123')
        self.assertEqual({r[0] for r in self.db.execute("SELECT kind FROM referral_targets WHERE slug='newhost'")}, {'wheel','profile'})
        await self.click('find')
        await send('newhost')
        self.assertIn('newhost',str(self.bot.api.call_args))

    async def test_week_audience_and_delivery(self):
        record(self.db, 'promo', 'TELEGRAM', 17)
        self.bot.store.toggle(10, 'caser')
        self.bot.store.enqueue(-1, 1, {'caser'})
        self.bot.store.finish(self.bot.store.pending()[0]['id'], 'sent')
        self.assertIn('17', (await self.click('week'))['text'])
        self.assertIn('Caser · 1', (await self.click('audience'))['text'])
        self.assertIn('Отправлено · 1', (await self.click('delivery'))['text'])

    async def test_separate_site_progress_and_rate_limit(self):
        self.bot.admin.app['scanner_status']['referrals'] = {
            'running': True, 'total': 200, 'checked': 90, 'upgrader': {
                'running': True, 'checked': 52, 'total': 920, 'hits_429': 2, 'remaining_429': 8,
                'previous_429': 50, 'requests': 54, 'saved_requests': 1, 'retry_at': 4102444800}}
        text = (await self.click('sites'))['text']
        for part in ('Caser', 'Upgrader', '52 / 920', '90 / 200', 'Пауза', '50 → 8'):
            self.assertIn(part, text)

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

    async def test_partner_batch_and_incomplete_panels(self):
        self.db.execute("DELETE FROM channels")
        names = [f'partner{i}' for i in range(6)]
        self.db.executemany("INSERT INTO channels VALUES(?,'TWITCH')", [(n,) for n in names])
        self.db.execute("CREATE TABLE partner_profiles(login TEXT PRIMARY KEY, sites TEXT, checked INTEGER)")
        self.db.execute("INSERT INTO partner_profiles VALUES('partner5','DogDrop',0)")
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        panels = [{'linkURL': 'https://raffles.caser.new/test'},
                  {'linkURL': 'https://upgrader.org/ru'}]
        response.json.side_effect = [
            [{'data': {'user': {'login': n, 'panels': panels}}} for n in names[:5]],
            [{'data': {'user': {'login': names[5], 'panels': None}}}],
        ]
        await partner_catalog.refresh(self.db, session)
        self.assertEqual([len(call.kwargs['json']) for call in session.post.call_args_list], [5, 1])
        groups = partner_catalog.catalog(self.db)
        self.assertEqual(groups['Caser'], names[:5])
        self.assertEqual(groups['Upgrader'], names[:5])
        self.assertEqual(groups['DogDrop'], names[5:])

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
