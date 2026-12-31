import asyncio
from contextlib import closing
import hmac
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from admin import Admin
from bot import Bot, Store
from incremental import read_cache, rebuild
from panel_api import register, mutate
from panel_controls import Controls, initialize, group_on
from panel_events import Journal
from partner_catalog import catalog
from referral_poller import ReferralPoller
import raffle_delivery
import scanner_stats


def signed(uid=101, age=0):
    fields = dict(auth_date=int(time.time())-age, user=json.dumps(dict(id=uid, first_name='Тест')),
                  query_id='query:example')
    text = '\n'.join(f'{k}={fields[k]}' for k in sorted(fields))
    key = hmac.digest(b'WebAppData', b'local-test', 'sha256')
    return urlencode({**fields, 'hash': hmac.digest(key, text.encode(), 'sha256').hex()})


def fixture(path):
    app = web.Application()
    store = Store(path/'bot.db')
    bot = Bot('local-test', store, -100, [1])
    bot.api = AsyncMock()
    scanner = Store(path/'scan.db')
    db = scanner.db
    db.executescript("""
        CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT);
        INSERT INTO channels VALUES(1,'bandurka34','TELEGRAM'),(2,'example','TWITCH');
        CREATE TABLE partner_profiles(login TEXT PRIMARY KEY, sites TEXT, checked INTEGER);
        INSERT INTO partner_profiles VALUES('example','Caser MagicDrop',100);
        CREATE TABLE raffles(id INTEGER PRIMARY KEY, channel TEXT, site TEXT, raffle_url TEXT,
                   raffle_id TEXT, first_seen TEXT, last_seen TEXT, message_count INTEGER, status TEXT);
    """)
    raffle_delivery.init(db)
    initialize(db)
    scanner_stats.start(db)
    db.commit()
    poller = ReferralPoller(scanner.path, None, None)
    poller.initialize()
    app['panel_draws'] = poller.live_draws
    store.remember_user(dict(id=101, username='owner'))
    store.remember_user(dict(id=222, username='user', first_name='<b>test</b>'))
    store.toggle(222, 'upgrader')
    app.update(bot=bot, scanner_store=scanner, store=store, scanner_status=dict(
        twitch='connected', telegram='online', vk='online', twitch_live_total=1,
        twitch_live_joined=1, twitch_live_channels=['example'], twitch_joined_channels=['example']),
        panel_controls=Controls(store), panel_journal=Journal(app), persist_event=asyncio.Event(),
        scanner_checkpoint=AsyncMock(), request_scanner_save=Mock())
    app['panel_controls'].defaults.update(caser=180, upgrader=45, cs2gold=30, harrydropper=30)
    bot.admin = Admin(bot, app, {101})
    register(app)
    return app


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.app = fixture(self.path)
        self.store = self.app['store']
        self.db = self.app['scanner_store'].db
        self.addCleanup(self.db.close)
        self.addCleanup(self.store.db.close)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.auth = {'X-Telegram-Init-Data': signed()}

    def change(self, action, key, value, **kwargs):
        return mutate(self.app, 101, dict(action=action, id=key, value=value, **kwargs))

    async def test_signed_owner_only_and_assets(self):
        for path in ('', 'style.css', 'icons.js', 'app.js'):
            response = await self.client.get('/panel/'+path)
            self.assertEqual(response.status, 200)
            await response.read()
        for value, code in [('', 401), (signed(222), 403), (signed(age=1900), 401),
                            (signed(age=-180), 401), (signed()+'&user=123', 401),
                            (signed().replace('101','102'), 401), (signed(), 200)]:
            r = await self.client.get('/panel/api', headers={'X-Telegram-Init-Data': value})
            self.assertEqual(r.status, code)
            draws = await self.client.get('/panel/draws', headers={'X-Telegram-Init-Data': value})
            self.assertEqual(draws.status, code)
        self.assertEqual((await draws.json())['rows'], [])
        self.assertIn('no-store', draws.headers['Cache-Control'])
        self.assertNotIn('local-test', await r.text())
        self.assertEqual((await self.client.post('/panel/api', json={})).status, 401)

    async def test_one_use_ticket(self):
        r = await self.client.get('/panel/api', headers=self.auth)
        data = dict(ticket=(await r.json())['ticket'], action='group', id='upgrader', value=True)
        for expected in (200, 409):
            r = await self.client.post('/panel/api', headers=self.auth, json=data)
            self.assertEqual(r.status, expected)
        self.assertTrue(group_on(self.store, 'upgrader'))
        self.assertTrue(self.app['persist_event'].is_set())

    def test_manual_multiple_empty_auto_and_restore(self):
        source = dict(name='example', platform='TWITCH')
        self.change('partners', 2, ['Caser','DogDrop','DogDrop'], **source)
        self.db.execute("UPDATE partner_profiles SET sites='BetBoom'")
        self.db.commit()
        out = self.path/'restored.db'
        with closing(sqlite3.connect(self.path/'scan.db')) as db:
            rebuild(out, read_cache(db))
        with closing(sqlite3.connect(out)) as db:
            groups = catalog(db)
            self.assertEqual(groups['Caser'], ['example'])
            self.assertEqual(groups['DogDrop'], ['example'])
            self.assertFalse(groups['BetBoom'])
        self.change('partners', 2, [], **source)
        self.assertEqual(catalog(self.db)['unknown'], ['example'])
        self.change('partners', 2, None, **source)
        self.assertEqual(catalog(self.db)['BetBoom'], ['example'])
        self.change('pause', 2, True, **source)
        self.assertNotIn('example', self.app['panel_controls'].active_twitch)
        self.change('remove', 2, True, **source)
        self.db.execute("INSERT INTO channels VALUES(2,'new','TWITCH')")
        self.assertFalse(self.db.execute('SELECT * FROM source_control').fetchall())
        with self.assertRaises(ValueError):
            self.change('remove', 2, True, **source)

    async def test_source_job_preserves_all_sites(self):
        self.change('source_add', 'TWITCH', 'NEW', sites=['MagicDrop','Caser'])
        with self.assertRaises(ValueError):
            self.change('source_add', 'TWITCH', 'new', sites=[])
        session = self.app['bot'].admin.app
        fake = Mock()
        fake.post.return_value = AsyncMock()
        response = AsyncMock()
        response.raise_for_status = Mock()
        response.json.return_value = {'data': {'user': {'id': '9'}}}
        fake.post.return_value.__aenter__.return_value = response
        with patch.dict(self.app['bot'].admin.__dict__, app={**session,'session':fake}):
            await self.app['bot'].admin.apply(self.app['bot'].admin.jobs()[0])
        for group in ['MagicDrop','Caser']:
            self.assertIn('new', catalog(self.db)[group])

    def test_ocr_and_caser_controls(self):
        self.change('ocr', 1, False, name='bandurka34', platform='TELEGRAM')
        self.assertNotIn('bandurka34', self.app['panel_controls'].ocr)
        self.change('caser_add', 'demoowner', None)
        rows = dict(self.db.execute("SELECT kind,id FROM referral_targets WHERE slug='demoowner'"))
        self.change('target', rows['wheel'], False, slug='demoowner')
        self.assertEqual(dict(self.db.execute("SELECT kind,enabled FROM referral_targets WHERE slug='demoowner'")),
                         {'wheel':0, 'profile':1})
        self.change('group','caser',True)
        self.assertFalse(group_on(self.store, 'caser_wheel'))
        self.assertTrue(group_on(self.store, 'caser'))

    async def test_route_api_and_stale_edits(self):
        self.store.harry_free_id = 101
        data = await (await self.client.get('/panel/api', headers=self.auth)).json()
        self.assertEqual(data['routes']['harry_free'], dict(owner=True, group=False, subscribers=False))
        change = dict(action='route', id='harry_free', previous=data['routes']['harry_free'],
                      value=dict(owner=True, group=True, subscribers=True), ticket=data['ticket'])
        response = await self.client.post('/panel/api', headers=self.auth, json=change)
        self.assertEqual(response.status, 200)
        result = await response.json()
        self.assertEqual(result['routes']['harry_free'], change['value'])
        self.assertEqual(result['routes']['harry_unknown'], change['previous'])
        self.assertEqual(result['routes']['cs2gold'], dict(owner=False, group=True, subscribers=False))
        self.assertIn('HarryDropper', result['audit'][0]['text'])
        change.update(ticket=result['ticket'], value=dict(owner=False, group=False, subscribers=False))
        self.assertEqual((await self.client.post('/panel/api', headers=self.auth, json=change)).status, 400)

    def test_restricted_and_failed_only(self):
        for change in [('group','harrydropper',True), ('group','cs2gold',False),
                       ('ban',101,True), ('option','ocr_seconds',True), ('interval','caser',1)]:
            with self.assertRaises(ValueError):
                self.change(*change)
        self.store.enqueue(-123, 1, {'upgrader'})
        row = self.store.pending()[0]
        with self.assertRaises(ValueError):
            self.change('retry', row['id'], True)
        self.store.finish(row['id'],'failed')
        self.change('retry',row['id'],True)
        self.assertTrue(self.store.pending())
        self.store.finish(row['id'],'failed')
        self.store.stop(222)
        with self.assertRaises(ValueError):
            self.change('retry',row['id'],True)

    async def test_compact_menu_keeps_fallback(self):
        with patch.dict('os.environ', RENDER_EXTERNAL_URL='https://unit.invalid'):
            await self.app['bot'].admin.home(101)
        rows = self.app['bot'].api.await_args.kwargs['reply_markup']['inline_keyboard']
        self.assertEqual(rows[0][0]['web_app']['url'], 'https://unit.invalid/panel/')
        self.assertIn('adm:classic', str(rows))

    def test_journal_bounds_and_does_not_store_bodies(self):
        journal = self.app['panel_journal']
        link = 'https://t.me/test/13'
        journal.received(link, time.monotonic()-1, 2)
        for _ in range(420):
            journal.record('Telegram · MagicDrop · Промокоды SECRET '+link,'Группа',
                           'Отправлено', time.monotonic())
        self.assertEqual(len(journal.events), 400)
        self.assertNotIn('SECRET', str(journal.events))
        self.assertGreaterEqual(journal.events[0]['seconds'], 3)
        journal.flush(self.app['scanner_store'])
        restored = Journal(self.app)
        restored.restore(self.app['scanner_store'])
        self.assertEqual(restored.events, journal.events)


    async def test_private_giveaways_and_promos_skip_group(self):
        import dogdrop_giveaways
        import magic_giveaways
        import feed
        sent = AsyncMock()
        private = Mock()
        route = raffle_delivery.Outbox(self.path/'scan.db', sent,
                                         group_enabled=lambda key: group_on(self.store, key),
                                         personal_enqueue=private)
        for module, key, link, category in [
            (dogdrop_giveaways, 'dogdrop', 'https://dogdrop.io/?g=demo0999', 'dogdrop'),
            (magic_giveaways, 'magic_raffle', 'https://magic-drop.win/giveaway/demo/xxxxx', 'magicdrop')
        ]:
            q = module.GiveawayQueue(self.path/'scan.db')
            q.routing = route
            self.change('group', key, False)
            self.assertEqual(q.enqueue(link, 'TELEGRAM', 'demo'), 1)
            self.assertEqual(q.enqueue(link, 'TWITCH', 'demo'), 0)
            self.assertTrue(await q.deliver_one(sent, AsyncMock()))
            self.assertEqual(private.call_args.args[1], {category})
            self.assertFalse(await q.deliver_one(sent, AsyncMock()))
        sent.assert_not_called()
        self.assertTrue(group_on(self.store, 'magicdrop'))
        self.change('group', 'magicdrop', False)
        route.enqueue([feed.magic_post('TWITCH', 'name', None, ['promo'])])
        self.assertEqual(private.call_count, 3)
        self.assertEqual(private.call_args.args[1], {'magicdrop'})
        self.assertFalse(self.db.execute('SELECT * FROM group_outbox').fetchone())

    async def test_youtube_follows_group_choice(self):
        from youtube_monitor import Monitor
        from test_youtube_monitor import VIDEO, UP
        send, private = AsyncMock(), Mock()
        outbox = raffle_delivery.Outbox(self.path/'scan.db', send,
                                         group_enabled=lambda key: group_on(self.store, key),
                                         personal_enqueue=private)
        monitor = Monitor(self.db, None, send, AsyncMock(), {}, outbox=outbox)
        with self.db:
            self.db.execute("INSERT INTO yt_raffles VALUES('upgrader','DEMO1','pending',?,?,?)",
                            (VIDEO, UP, 'Demo'))
        await monitor.deliver()
        await monitor.deliver()
        private.assert_called_once()
        self.assertEqual(private.call_args.args[1], {'upgrader'})
        self.assertFalse(self.db.execute('SELECT * FROM group_outbox').fetchone())
        send.assert_not_called()

    async def test_job_status_and_access_after_stop(self):
        self.store.harry_free_id = 222
        self.store.toggle(222, 'harrydropper')
        self.store.stop(222)
        r = await self.client.get('/panel/api', headers=self.auth)
        data = await r.json()
        self.assertFalse(data['sites']['harrydropper']['owner_enabled'])
        self.assertEqual(data['sources'][1]['label'], 'В эфире · чат читается')
        self.assertEqual(data['sources'][1]['sites'], ['Caser', 'MagicDrop'])

    def test_pause_interval_and_guard_against_bursts(self):
        self.change('interval', 'upgrader', 300)
        self.change('site_pause', 'upgrader', True)
        self.assertEqual(Controls(self.store).interval('upgrader'), 300)
        with self.assertRaises(ValueError):
            self.change('check','upgrader',None)
        self.change('site_pause', 'upgrader', False)
        self.change('check','upgrader',None)
        with self.assertRaises(ValueError):
            self.change('check','upgrader',None)
