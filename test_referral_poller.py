import asyncio
import copy
from contextlib import closing
import json
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from referral_poller import ReferralPoller, Target, extract_targets, parse_target_url


class ReferralPollerTests(unittest.TestCase):
    def setUp(self):
        self.path = tempfile.mktemp(suffix=".sqlite3")
        self.seed_patch = patch('referral_poller.CASER_PROFILES_PATH', Path(self.path + '.json'))
        self.seed_patch.start()
        self.addCleanup(self.seed_patch.stop)
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE raffles (id INTEGER PRIMARY KEY, channel TEXT, site TEXT, raffle_url TEXT, "
            "raffle_id TEXT, first_seen TEXT, last_seen TEXT, message_count INTEGER, status TEXT)"
        )
        conn.execute(
            "CREATE TABLE yt_raffles (site TEXT, code TEXT, state TEXT, video TEXT, url TEXT, author TEXT, "
            "PRIMARY KEY(site,code))"
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass

    def test_parses_profile_and_full_raffle_urls(self):
        upgrader = parse_target_url("https://raffles.upgrader.best/r/AbC123")
        upgrader_full = parse_target_url("https://raffles.upgrader.vip/creator/r/AbC123")
        caser = parse_target_url("https://raffles.caser.gg/creator/r/X9Y8Z7")
        self.assertEqual((upgrader.site, upgrader.kind, upgrader.code), ("upgrader", "raffle", "ABC123"))
        self.assertEqual((upgrader_full.site, upgrader_full.kind, upgrader_full.slug, upgrader_full.code),
                         ("upgrader", "raffle", "creator", "ABC123"))
        self.assertEqual((caser.site, caser.slug, caser.code), ("caser", "creator", "X9Y8Z7"))
        self.assertEqual(len(extract_targets("https://raffles.upgrader.vip/host and https://raffles.upgrader.vip/host")), 1)

    def test_extracts_sitemap_profile_and_raffle_urls(self):
        xml = b'''<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>https://raffles.upgrader.vip/creator</loc></url>
            <url><loc>https://raffles.upgrader.vip/r/ABC123</loc></url>
            <url><loc>https://example.com/ignored</loc></url>
        </urlset>'''
        urls = ReferralPoller.extract_sitemap_urls(xml)
        targets = [parse_target_url(url) for url in urls]
        self.assertEqual([(t.kind, t.key) for t in targets if t and t.site == "upgrader"],
                         [("profile", "creator"), ("raffle", "ABC123")])
        self.assertEqual(parse_target_url("https://raffles.upgrader.vip/jj").kind, "profile")

    def test_legacy_rows_are_migrated_without_reposting(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "INSERT INTO raffles VALUES (1,'creator','caser','https://raffles.caser.gg/creator/r/X9Y8Z7',"
            "'caser_X9Y8Z7','2026-01-01','2026-01-01',1,'active')"
        )
        conn.commit()
        conn.close()
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM referral_seen").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT published FROM referral_seen").fetchone()[0], 1)
        self.assertEqual({r[0] for r in conn.execute("SELECT kind FROM referral_targets")},
                         {'raffle', 'profile', 'wheel'})
        conn.close()

    def test_first_profile_poll_is_baseline_and_new_code_is_notified(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target("upgrader", "profile", "host", "https://raffles.upgrader.vip/host", "host")
        item = {"code": "ABC123", "status": "active", "title": "Knife"}
        self.assertIsNone(poller._record(target, "host", item, baseline=True))
        self.assertIsNone(poller._record(target, "host", item, baseline=False))
        item2 = {"code": "DEF456", "status": "active", "title": "Gloves"}
        event = poller._record(target, "host", item2, baseline=False)
        self.assertEqual((event["code"], event["url"]), ("DEF456", "https://raffles.upgrader.vip/r/DEF456"))

    def test_existing_message_reservation_blocks_api_repost(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        conn = sqlite3.connect(self.path)
        conn.execute("INSERT INTO yt_raffles(site,code,state) VALUES('upgrader','ABC123','external')")
        conn.commit()
        conn.close()
        target = Target("upgrader", "raffle", "ABC123", "https://raffles.upgrader.vip/r/ABC123", code="ABC123")
        item = {"code": "ABC123", "status": "active", "title": "Knife"}
        self.assertIsNone(poller._record(target, "creator", item, baseline=False))
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("SELECT published FROM referral_seen").fetchone()[0], 1)
        conn.close()

    def test_process_results_records_discoveries_and_target_state(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target("upgrader", "profile", "creator",
                        "https://raffles.upgrader.vip/creator", slug="creator")
        poller.register_url(target.url, seeded=False)
        row = (1, target.site, target.kind, target.key, target.url,
               target.slug, target.code, 0)
        item = {"code": "ABC123", "status": "active", "title": "Knife",
                "host": {"page": "creator"}}

        events = poller._process_results([(row, (target, [("creator", item)], False, None))])

        self.assertEqual([event["code"] for event in events], ["ABC123"])
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("SELECT fail_count FROM referral_targets WHERE target_key='creator'").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM referral_targets WHERE target_key='creator'").fetchone()[0], 1)
        conn.close()

    def test_disabled_site_uses_personal_callback(self):
        personal = []
        poller = ReferralPoller(self.path, AsyncMock(), -100, group_enabled=lambda site: False,
                                personal_enqueue=lambda body, categories, key: personal.append((body, categories, key)))
        poller.initialize()
        conn = sqlite3.connect(self.path)
        conn.execute("INSERT INTO referral_seen(site,identity,raffle_url,slug,code,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                     ('upgrader', 'ABC123', 'https://raffles.upgrader.vip/r/ABC123', 'host', 'ABC123', 'now', 'now'))
        seen_id = conn.execute('SELECT id FROM referral_seen').fetchone()[0]
        conn.commit(); conn.close()
        event = {'site':'upgrader','slug':'host','code':'ABC123','url':'https://raffles.upgrader.vip/r/ABC123',
                 'title':'Knife','item':{},'seen_id':seen_id}
        asyncio.run(poller._publish(event))
        poller.tg_client.send_message.assert_not_awaited()
        self.assertEqual(personal[0][1], {'upgrader'})

    def wheel(self, **changes):
        # Public /api/w/csr/state response, with player data omitted.
        item = {'code': 'USP8KC', 'title': None, 'status': 'active',
                'skin': {'name': 'Stiletto Knife | Doppler Phase 1 (Factory New)',
                         'image': '/skin/7993045525', 'price': 48307},
                'created_at': '2026-11-05T11:32:04.091167+00:00',
                'prize': {'count': 1, 'index': 1, 'source': 'balance'},
                'finish_mode': 'manual', 'ends_at': None, 'entry': 'promo',
                'min_deposit': None, 'promo': 'CSR'}
        item.update(changes)
        return item

    def test_profile_registration_also_monitors_wheel_without_resetting_baseline(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        poller.register_url('https://raffles.caser.gg/csr/r/ABC123', seeded=True)
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("SELECT kind FROM referral_targets WHERE slug='csr'").fetchall()
        self.assertEqual({r[0] for r in rows}, {'raffle', 'profile', 'wheel'})
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        poller._set_target_state(target)
        poller.register_url('https://raffles.caser.gg/csr', seeded=True)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT seeded FROM referral_targets WHERE kind='wheel' AND slug='csr'").fetchone()[0], 0)

    def test_wheel_fetches_state_independently_of_ticket_draws(self):
        poller = ReferralPoller(self.path, None, None)
        expected = self.wheel()
        async def request(session, url):
            if url.endswith('/api/w/csr/state'):
                return {'raffle': expected, 'ready': True, 'history': []}
            raise AssertionError('Wheel must use the state endpoint')
        with patch.object(poller, '_request_json', side_effect=request):
            result = asyncio.run(poller._poll_target(None, (1, 'caser', 'wheel', 'csr',
                                      'https://raffles.caser.new/csr', 'csr', None, 0)))
        self.assertIsNone(result[3])
        self.assertEqual(result[1], [('csr', expected)])

    def test_wheel_uses_profile_url_and_persists_deduplication(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        self.assertIsNone(poller._record(target, 'csr', self.wheel(), baseline=True))
        item = self.wheel(code='NEW123')
        event = poller._record(target, 'csr', item)
        self.assertIsNotNone(event)
        self.assertEqual(event['url'], 'https://raffles.caser.new/csr')
        poller._mark_published(event['seen_id'])
        restarted = ReferralPoller(self.path, None, None)
        restarted.initialize()
        self.assertIsNone(restarted._record(target, 'csr', item))

    def test_wheel_ignores_price_participants_and_retries_failed_delivery(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        first = poller._record(target, 'csr', self.wheel())
        changed = self.wheel()
        changed['skin']['price'] = 50000
        changed.update(participants=400, entries=400, deposits_sum=9999)
        retry = poller._record(target, 'csr', changed)
        self.assertEqual(retry['seen_id'], first['seen_id'])
        poller._mark_published(first['seen_id'])
        self.assertIsNone(poller._record(target, 'csr', changed))

    def test_same_wheel_code_notifies_prize_change_but_tickets_do_not(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        wheel = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        ticket = Target('caser', 'profile', 'csr', wheel.url, 'csr')
        item = self.wheel()
        for target in (wheel, ticket):
            poller._record(target, 'csr', item, baseline=True)
        other = copy.deepcopy(item)
        other['skin'] = {'name': 'Another Knife (Factory New)', 'image': '/skin/42', 'price': 100}
        self.assertIsNotNone(poller._record(wheel, 'csr', other))
        self.assertIsNone(poller._record(ticket, 'csr', other))

    def test_wheel_repeated_skin_new_round_and_next_prize_are_distinct(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        poller._record(target, 'csr', self.wheel(), baseline=True)
        self.assertIsNotNone(poller._record(target, 'csr', self.wheel(code='NEXT12')))
        self.assertIsNotNone(poller._record(target, 'csr', self.wheel(prize={'count': 2, 'index': 2})))
        self.assertIsNone(poller._record(target, 'csr', self.wheel(status='finished')))

    def test_published_id_is_the_raffle_row_even_if_reservation_ids_differ(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        with closing(sqlite3.connect(self.path)) as conn:
            for i in range(20):
                conn.execute('INSERT INTO yt_raffles(site,code) VALUES(?,?)', ('caser', str(i)))
            conn.commit()
        target = Target('caser', 'profile', 'csr', 'https://raffles.caser.new/csr', 'csr')
        event = poller._record(target, 'csr', self.wheel())
        poller._mark_published(event['seen_id'])
        self.assertIsNone(poller._record(target, 'csr', self.wheel()))

    def test_profile_seeds_merge_and_existing_profiles_gain_wheel_monitoring(self):
        seed_path = Path(self.path + '.json')
        self.addCleanup(lambda: seed_path.unlink(missing_ok=True))
        seed_path.write_text(json.dumps(['csr', 'CSR', 'badbell', '../invalid']), encoding='utf8')
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("SELECT kind,slug FROM referral_targets WHERE site='caser'").fetchall()
        self.assertEqual(set(rows), {('profile', 'csr'), ('wheel', 'csr'),
                                     ('profile', 'badbell'), ('wheel', 'badbell')})


    def test_adjacent_links_do_not_create_fake_profiles(self):
        links = extract_targets('https://raffles.caser.gg/sergohttps://raffles.caser.new/abc/r/123456')
        self.assertEqual([t.key for t in links], ['sergo', 'abc/123456'])

    def test_wheel_report_distinguishes_404_empty_and_invalid_responses(self):
        poller = ReferralPoller(self.path, None, None)
        row = (1, 'caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr', None, 1)
        for payload, reason in [(None, 'HTTP 404'), ({}, 'Invalid Caser wheel state'),
                                ({'raffle': None}, None), ({'raffle': self.wheel()}, None)]:
            with patch.object(poller, '_request_json', new=AsyncMock(return_value=payload)):
                result = asyncio.run(poller._poll_target(None, row))
            self.assertEqual(str(result[3]) if result[3] else None, reason)
        self.assertEqual(poller.error_label(TimeoutError()), 'Timeout')
        self.assertEqual(poller.error_label(ValueError('secret')), 'ValueError')

    def test_cycle_snapshot_and_automatic_counts(self):
        poller = ReferralPoller(self.path, None, None, personal_enqueue=lambda *a: 1)
        poller.initialize()
        poller.register_url('https://raffles.caser.new/csr', seeded=False)
        async def fetch(session, url):
            return {'raffle': self.wheel()} if url.endswith('/state') else {'current': None}
        with patch.object(poller, '_request_json', side_effect=fetch), patch.object(poller, 'refresh_sitemap', new=AsyncMock()):
            self.assertEqual(asyncio.run(poller.poll_once()), 1)
            self.assertEqual(asyncio.run(poller.poll_once()), 0)
        self.assertEqual(poller.report['checked'], 2)
        self.assertEqual(poller.report['active']['csr']['code'], 'USP8KC')
        self.assertEqual(list(poller.live_draws.rows['caser']), ['https://raffles.caser.new/csr'])
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT sum(amount) FROM scanner_daily WHERE kind='raffle' AND source='caser'").fetchone()[0], 1)

    def test_wheel_malformed_response_does_not_clear_initial_baseline(self):
        poller = ReferralPoller(self.path, None, None)
        with patch.object(poller, '_request_json', new=AsyncMock(return_value={'error': 'Unavailable'})):
            result = asyncio.run(poller._poll_target(None, (1, 'caser', 'wheel', 'csr',
                                  'https://raffles.caser.new/csr', 'csr', None, 1)))
        self.assertIsNotNone(result[3])

    def test_upgrader_retry_after_and_global_gate(self):
        import referral_poller as rp
        self.assertEqual(rp.retry_seconds("120", 0), 120)
        self.assertEqual(rp.retry_seconds("Thu, 01 Jan 1970 00:01:00 GMT", 10), 50)
        self.assertIsNone(rp.retry_seconds("oops", 10))
        gate = rp.UpgraderPacer({}, 0.5)
        now = [10.0]
        async def sleep(seconds):
            now[0] += seconds
        async def run():
            await gate.wait()
            await gate.wait()
            self.assertEqual(now[0], 10.5)
            gate.limited('90')
            gate.limited('1')
            await gate.wait()
            self.assertGreaterEqual(now[0], 100.5)
            self.assertGreater(gate.gap, 0.5)
            gate.limited(None)
            await gate.wait()
            self.assertGreaterEqual(now[0], 130.5)
        with patch('referral_poller.time', monotonic=lambda: now[0], time=lambda: now[0]), \
                patch('referral_poller.asyncio.sleep', side_effect=sleep):
            asyncio.run(run())

    def test_only_upgrader_shares_the_429_pause(self):
        poller = ReferralPoller(self.path, None, None)
        session = MagicMock()
        def reply(status):
            cm = MagicMock()
            result = cm.__aenter__.return_value
            result.status = status
            result.headers = {'Retry-After': '78'}
            result.raise_for_status = MagicMock()
            result.json = AsyncMock(return_value={'active': []})
            return cm
        session.get.side_effect = [reply(429), reply(200), reply(200)]
        with patch.object(poller.pacer, 'wait', new=AsyncMock()) as wait, \
                patch.object(poller.pacer, 'limited') as limited:
            asyncio.run(poller._request_json(session, 'https://raffles.upgrader.vip/api/hosts/jj'))
            asyncio.run(poller._request_json(session, 'https://raffles.caser.new/api/w/jj/state'))
        self.assertEqual(wait.await_count, 2)
        limited.assert_called_once_with('78')

    def test_profile_data_replaces_redundant_detail_requests(self):
        personal = []
        poller = ReferralPoller(self.path, None, None, personal_enqueue=lambda *args: personal.append(args))
        poller.initialize()
        poller.register_url('https://raffles.upgrader.vip/creator', seeded=False)
        with closing(poller._connect()) as db:
            for code in ('LIVE12','DONE12','EXTRA1','creator/r/EXTRA1'):
                url = 'https://raffles.upgrader.vip/' + (code if '/' in code else 'r/'+code)
                poller._insert_target(db, parse_target_url(url), seeded=True)
            db.execute("UPDATE referral_targets SET last_error='HTTP 429',fail_count=3")
            db.commit()
        calls = []
        async def fetch(session, url):
            calls.append(url)
            if '/hosts/' in url:
                return {'active':[{'code':'LIVE12','status':'active'}],
                        'finished':[{'code':'DONE12','status':'finished'}]}
            return {'raffle':{'code':'EXTRA1','status':'finished'}}
        with patch.object(poller,'_request_json',side_effect=fetch), patch.object(poller,'refresh_sitemap',new=AsyncMock()):
            self.assertEqual(asyncio.run(poller.poll_once('upgrader')), 1)
        self.assertEqual(len(calls),2)
        self.assertTrue(calls[-1].endswith('/EXTRA1'))
        self.assertEqual(len(personal),1)
        report = poller.report['upgrader']
        self.assertEqual((report['checked'],report['saved_requests'],report['remaining_429']), (5,3,0))
        self.assertEqual(report['previous_429'],5)
        with closing(poller._connect()) as db:
            self.assertEqual(db.execute("SELECT sum(fail_count) FROM referral_targets").fetchone()[0],0)

    def test_failed_profile_keeps_baseline_and_detail_fallback(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        poller.register_url('https://raffles.upgrader.vip/creator')
        poller.register_url('https://raffles.upgrader.vip/r/ABC123')
        async def fetch(session,url):
            if '/hosts/' in url:
                raise RuntimeError('HTTP 429')
            return {'raffle':{'code':'ABC123','status':'finished'}}
        with patch.object(poller,'_request_json',side_effect=fetch), patch.object(poller,'refresh_sitemap',new=AsyncMock()):
            asyncio.run(poller.poll_once('upgrader'))
        with closing(poller._connect()) as db:
            result = db.execute("SELECT seeded,last_error FROM referral_targets WHERE kind='profile'").fetchone()
            self.assertEqual(result,(1,'HTTP 429'))
        self.assertEqual(poller.report['upgrader']['remaining_429'],1)

    def test_remove_only_confirmed_caser_addresses_without_losing_history(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        with closing(poller._connect()) as db:
            # Model a legacy snapshot predating the exclusions.
            db.execute('DELETE FROM caser_retired')
            for slug in ('sheva', 'closetapehttps', 'closetape', 'sheva2'):
                url = f'https://raffles.caser.gg/{slug}/r/ABC123'
                db.execute("INSERT INTO raffles(site,raffle_url,raffle_id) VALUES('caser',?,?)", (url,slug))
                poller._insert_target(db, parse_target_url(url))
            db.execute("INSERT INTO referral_targets(site,kind,slug,target_key,target_url) VALUES('upgrader','profile','sheva','sheva','ok')")
            db.commit()
        fresh = ReferralPoller(self.path,None,None)
        fresh.initialize()
        fresh.register_url('https://raffles.caser.new/closetapehttps')
        with closing(fresh._connect()) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT slug FROM referral_targets WHERE site='caser'")},
                             {'sheva2','closetape'})
            self.assertEqual(db.execute('SELECT count(*) FROM referral_seen').fetchone()[0],4)
            self.assertEqual(db.execute("SELECT count(*) FROM referral_targets WHERE site='upgrader'").fetchone()[0],1)

    def test_repair_requires_successful_upgrader_counterpart(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        for path in ['r/ABC123HTTPS', 'r/DEF123HTTPS', 'r/ABC123', 'namehttps', 'r/ABC1234HTTPS']:
            poller.register_url('https://raffles.upgrader.vip/' + path)
        with closing(poller._connect()) as db:
            db.execute("""UPDATE referral_targets SET last_error='HTTP 404',fail_count=4,
                          last_checked=datetime('now','localtime') WHERE target_key LIKE '%https'""")
            db.execute("UPDATE referral_targets SET last_checked='2026-12-24' WHERE target_key='ABC123'")
            poller._repair_upgrader_links(db)
            poller._repair_upgrader_links(db)
            rows = dict(db.execute("SELECT target_key,enabled FROM referral_targets"))
            self.assertEqual(rows, {'ABC123HTTPS':0, 'ABC123':1, 'DEF123HTTPS':1,
                                    'DEF123':1, 'namehttps':1, 'ABC1234HTTPS':1})
            self.assertEqual(db.execute("SELECT seeded FROM referral_targets WHERE target_key='DEF123'").fetchone()[0], 1)

    def test_upgrader_missing_links_back_off_without_losing_targets(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        poller.register_url('https://raffles.upgrader.vip/r/XYZ123')
        poller.register_url('https://raffles.upgrader.vip/creator')
        with closing(poller._connect()) as db:
            db.execute("""UPDATE referral_targets SET last_error='HTTP 404',fail_count=4,
                          last_checked=datetime('now','localtime') WHERE kind='raffle'""")
            db.commit()
        self.assertEqual([row[2] for row in poller._targets('upgrader')], ['profile'])
        with closing(poller._connect()) as db:
            db.execute("UPDATE referral_targets SET last_checked=datetime('now','localtime','-25 hours')")
            db.commit()
        self.assertEqual(len(poller._targets('upgrader')), 2)
        self.assertEqual(poller._targets('caser'), [])

    def test_discovery_validates_actual_raffles_and_resumes_without_reposting(self):
        from caser_discovery import discover
        calls = []
        async def read(url):
            calls.append(url)
            if 'unknown' in url:
                raise LookupError('HTTP 404')
            if 'empty' in url:
                return {'raffle':None} if url.endswith('/state') else {'current':None}
            if 'wrong' in url:
                return {'error':'upstream'}
            return {'raffle':self.wheel()} if url.endswith('/state') else {'current': self.wheel(code='TICKET')}
        poller = ReferralPoller(self.path,None,None)
        poller.initialize()
        report = {}
        for _ in range(2):
            asyncio.run(discover(self.path, ['good','empty','unknown','wrong','good','../bad'],
                                 read, report, delay=0))
        self.assertEqual(report['found']['good']['wheel']['code'], 'USP8KC')
        self.assertEqual(report['found']['good']['ticket']['code'], 'TICKET')
        self.assertNotIn('empty', report['found'])
        self.assertEqual(report['missing'], 1)
        self.assertEqual(report['failed'], 1)
        self.assertEqual(calls.count('good/state'), 1)
        with closing(poller._connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM referral_targets').fetchone()[0],0)

    def test_discovery_stops_on_access_or_rate_limits(self):
        from caser_discovery import discover
        for status in (403,429):
            read = AsyncMock(side_effect=RuntimeError(f'HTTP {status}'))
            report = {}
            asyncio.run(discover(self.path, ['host1','host2'],read, report, delay=0))
            self.assertEqual(read.await_count,1)
            self.assertEqual(report['stopped'],f'HTTP {status}')

    def test_wheel_changes_receive_distinct_personal_delivery_keys(self):
        personal = []
        poller = ReferralPoller(self.path, None, None,
                                personal_enqueue=lambda body, categories, key: personal.append((body, key)))
        poller.initialize()
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        for item in (self.wheel(), self.wheel(prize={'count': 2, 'index': 2})):
            event = poller._record(target, 'csr', item)
            asyncio.run(poller._publish(event))
        self.assertEqual(len(personal), 2)
        self.assertNotEqual(personal[0][1], personal[1][1])
        self.assertIn('https://raffles.caser.new/csr', personal[0][0])
        self.assertNotIn('/r/', personal[0][0])

    def test_published_wheel_does_not_block_ticket_raffle_with_same_code(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        event = poller._record(target, 'csr', self.wheel())
        poller._mark_published(event['seen_id'])
        ticket = Target('caser', 'profile', 'csr', target.url, 'csr')
        self.assertIsNotNone(poller._record(ticket, 'csr', self.wheel()))

    def test_baseline_wheel_then_empty_page_keeps_new_round_notifications(self):
        poller = ReferralPoller(self.path, None, None)
        poller.initialize()
        poller.register_url('https://raffles.caser.new/csr')
        target = Target('caser', 'wheel', 'csr', 'https://raffles.caser.new/csr', 'csr')
        row = (1, 'caser', 'wheel', 'csr', target.url, 'csr', None, 1)
        self.assertEqual(poller._process_results([(row, (target, [('csr', self.wheel())], True, None))]), [])
        row = (*row[:7], 0)
        self.assertEqual(poller._process_results([(row, (target, [], True, None))]), [])
        events = poller._process_results([(row, (target, [('csr', self.wheel(code='NEXT12'))], True, None))])
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
