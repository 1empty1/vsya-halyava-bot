import asyncio
import copy
from contextlib import closing
import json
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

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
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT sum(amount) FROM scanner_daily WHERE kind='raffle' AND source='caser'").fetchone()[0], 1)

    def test_wheel_malformed_response_does_not_clear_initial_baseline(self):
        poller = ReferralPoller(self.path, None, None)
        with patch.object(poller, '_request_json', new=AsyncMock(return_value={'error': 'Unavailable'})):
            result = asyncio.run(poller._poll_target(None, (1, 'caser', 'wheel', 'csr',
                                  'https://raffles.caser.new/csr', 'csr', None, 1)))
        self.assertIsNotNone(result[3])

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
