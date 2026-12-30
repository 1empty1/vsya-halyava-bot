from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from bot import Store
from deadline_alerts import DeadlineWatch, DEFAULTS, with_leader
from panel_api import mutate
from panel_controls import Controls
from referral_poller import ReferralPoller, Target
from test_panel import fixture


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.app = fixture(Path(root))
        self.store = self.app['store']
        self.store.harry_free_id = 101
        self.store.all_on(222)
        self.addCleanup(self.store.db.close)
        self.scan = self.app['scanner_store']
        self.db = self.scan.db
        self.addCleanup(self.db.close)
        self.controls = self.app['panel_controls']
        self.watch = self.restart()
        self.target = Target('upgrader', 'profile', 'demo', '', 'demo')
        self.now = int(time.time())
        self.detail = AsyncMock()
        self.data = dict(status='active', code='FIRST1', type='tickets', price=4200,
                         ticket=70, sold=30, users=4, ends_at=iso(self.now+900),
                         full='A & B', promo='<x>')

    def restart(self):
        return DeadlineWatch(self.db, self.controls, self.store.enqueue_deadline, {})

    async def check(self, seeded=False, **values):
        with patch('deadline_alerts.time.time', return_value=self.now):
            await self.watch.check(self.target, 'demo', dict(self.data, **values), seeded, self.detail)

    def bodies(self):
        return [row['body'] for row in self.store.pending()]

    async def test_exact_threshold_owner_only_short_draw_and_renewals(self):
        await self.check(seeded=True)
        self.assertEqual([r['user_id'] for r in self.store.pending()], [101])
        text, = self.bodies()
        self.assertIn('A &amp; B', text)
        self.assertIn('&lt;x&gt;', text)
        self.assertIn('https://raffles.upgrader.vip/r/FIRST1', text)
        self.watch = self.restart()
        await self.check(ends_at=iso(self.now+1600))
        await self.check(code='ABOVE1', sold=31)
        await self.check(code='ABOVE1', sold=1, ends_at=iso(self.now+1400))
        await self.check(code='ABOVE2', type='random', sold=31)
        self.assertEqual(len(self.bodies()), 1)
        self.detail.assert_not_awaited()
        self.assertTrue(self.store.still_wanted(self.store.pending()[0]))
        with patch('bot.time.time', return_value=self.now+1000):
            self.assertFalse(self.store.still_wanted(self.store.pending()[0]))

    async def test_hidden_first_timer_then_no_reposts_or_old_backlog(self):
        await self.check(open_ended=True, ends_at=iso(self.now+1801))
        self.assertFalse(self.bodies())
        self.now += 1
        await self.check(open_ended=True, ends_at=iso(self.now+1800))
        self.assertIn('Скрытый таймер', self.bodies()[0])
        await self.check(code='OLDD01', open_ended=True, seeded=True)
        await self.check(code='OLDD02', open_ended=True, ends_at=iso(self.now+1850))
        self.now += 1900
        await self.check(code='OLDD02', open_ended=True, ends_at=iso(self.now+1750))
        await self.check(open_ended=True, ends_at=iso(self.now+1700))
        self.assertEqual(len(self.bodies()), 1)

    async def test_old_payload_and_ordinary_publication_are_independent(self):
        for code, delta in [('OLD001', -900), ('FRESH1', 900)]:
            payload = json.dumps({'ends_at':iso(self.now+delta)})
            with self.db:
                self.db.execute("""INSERT INTO referral_seen
                    (site,identity,raffle_url,first_seen,last_seen,payload,published)
                    VALUES('upgrader',?,'','x','x',?,1)""", (code, payload))
            await self.check(code=code, open_ended=True)
        self.assertEqual(len(self.bodies()), 1)
        self.assertIn('/r/FRESH1', self.bodies()[0])

    async def test_auction_ranking_and_boundary(self):
        self.data.update(type='auction', users=2, price=10000)
        for code, high in [('PASS01',15000), ('FAIL01',15000.01)]:
            item = dict(self.data, code=code)
            self.detail.return_value = with_leader(item, {'entries':[{'amount':5500},{'amount':high}]})
            await self.check(code=code)
        self.assertEqual(len(self.bodies()), 1)
        self.assertIn('15 000 ₽', self.bodies()[0])
        await self.check(code='EMPTY1', users=0)
        await self.check(code='LATER1', ends_at=iso(self.now+3600))
        self.assertEqual(self.detail.await_count, 2)
        self.assertEqual(len(self.bodies()), 2)

    async def test_no_false_zero_or_stale_ranking(self):
        self.data.update(type='auction')
        self.detail.return_value = with_leader(self.data, {'people':[{'amount':1}]})
        await self.check()
        self.detail.return_value = dict(self.data, _highest='1', ends_at=iso(self.now+2200))
        await self.check()
        self.assertFalse(self.bodies())
        self.detail.return_value = dict(self.data, _highest='500')
        await self.check()
        self.assertEqual(len(self.bodies()), 1)

    async def test_wheel_multi_prize_and_incomplete_data(self):
        self.data.update(type='wheel', min_deposit=500, users=20, prize={'count':4}, price=5000)
        await self.check()
        self.assertIn('20 000 ₽', self.bodies()[0])
        await self.check(code='FAIL01', users=21)
        await self.check(code='FAIL02', min_deposit=None)
        await self.check(code='FAIL03', users=None)
        await self.check(code='FAIL04', paused=True)
        await self.check(code='FAIL05', status='finished')
        await self.check(code='FAIL06', ends_at=None)
        await self.check(code='FAIL07', ends_at=iso(self.now-1))
        await self.check(code='FAIL08', prize={'index':2,'count':4})
        await self.check(code='FAIL09', users=0, price=100)
        self.assertEqual(len(self.bodies()), 1)
        await self.check(code='PASS02', users=0, prizes=[{'price':200},{'skin':{'price':300}}])
        self.assertIn('500 ₽', self.bodies()[-1])

    async def test_caser_manual_roulette_and_duplicate_queue_protection(self):
        self.target = Target('caser', 'profile', 'demo', '', 'demo')
        await self.check(type='random', participants=8, tickets_total=20, ticket_price=105,
                         finish_mode='manual', skin={'price':4200,'name':'Skin'})
        self.assertIn('20 × 105 ₽', self.bodies()[0])
        with self.db:
            self.db.execute('DELETE FROM deadline_watch')
        await self.check(type='random', participants=8, tickets_total=20, ticket_price=105,
                         finish_mode='manual', skin={'price':4200,'name':'Skin'})
        self.assertEqual(len(self.bodies()), 1)

    async def test_caser_auction_and_wheel_in_same_poll(self):
        poller = ReferralPoller(self.scan.path, None, None)
        poller.deadlines = self.watch
        poller.register_url('https://raffles.caser.new/demo/r/ABC123')
        with self.db:
            self.db.execute("UPDATE referral_targets SET enabled=0 WHERE slug!='demo'")
        draw = dict(code='ABC123', status='active', type='auction', participants=2, finish_mode='manual',
                    skin={'name':'Knife','price':10000}, ends_at=iso(self.now+1000))

        async def fetch(session, url):
            if url.endswith('/state'):
                return {'entries_total': 2, 'raffle':dict(draw, code='OTHER1', min_deposit=100)}
            if url.endswith('/draws'):
                return {'current':draw}
            return {'draw':draw, 'people_total':2, 'people':[{'amount':850},{'amount':1500}]}
        with patch.object(poller, '_request_json', side_effect=fetch) as read:
            await poller.poll_once('caser')
            self.assertEqual(read.await_count, 3)
        self.assertEqual(len(self.bodies()), 2)
        self.assertIn('Дедлайн организатора', self.bodies()[0])
        self.assertIn('1 500 ₽', self.bodies()[0])
        self.assertIn('https://raffles.caser.new/demo/r/ABC123', self.bodies()[0])
        self.assertIn('https://raffles.caser.new/demo"', self.bodies()[1])

    async def test_upgrader_profile_and_sitemap_code_once(self):
        poller = ReferralPoller(self.scan.path, None, None)
        poller.deadlines = self.watch
        poller._store_sitemap('<urlset><loc>https://raffles.upgrader.vip/demo</loc>'
                              '<loc>https://raffles.upgrader.vip/r/FIRST1</loc></urlset>')
        with patch.object(poller, 'refresh_sitemap', new=AsyncMock()), patch.object(
                poller, '_request_json', return_value={'active':[self.data]}) as read:
            await poller.poll_once('upgrader')
            self.assertEqual(read.await_count, 1)
        self.assertEqual(len(self.bodies()), 1)

    async def test_settings_permissions_and_expiry(self):
        new = dict(DEFAULTS, minimum=4400)
        change = dict(action='deadlines', id='owner', previous=DEFAULTS, value=new)
        with self.assertRaises(ValueError):
            mutate(self.app, 222, change)
        with self.assertRaises(ValueError):
            mutate(self.app, 101, dict(change, value=dict(new, minutes=0)))
        mutate(self.app, 101, change)
        self.assertEqual(Controls(self.store).settings['deadlines'], new)
        await self.check()
        self.assertFalse(self.bodies())
        self.store.stop(101)
        await self.check(code='PASS03', price=5000)
        self.assertFalse(self.bodies())
