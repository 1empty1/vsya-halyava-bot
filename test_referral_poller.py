import asyncio
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock

from referral_poller import ReferralPoller, Target, extract_targets, parse_target_url


class ReferralPollerTests(unittest.TestCase):
    def setUp(self):
        self.path = tempfile.mktemp(suffix=".sqlite3")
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
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM referral_targets").fetchone()[0], 1)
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


if __name__ == "__main__":
    unittest.main()
