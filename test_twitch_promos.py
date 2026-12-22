import asyncio
import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from twitch_reader import Reader, parse_line


class TwitchPromoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        spec = importlib.util.spec_from_file_location(
            'twitch_scanner_test', Path(__file__).with_name('scanner_cloud.py'))
        self.module = importlib.util.module_from_spec(spec)
        environment = dict(TWITCH_TOKEN='oauth:test', TG_API_ID='1',
                           TG_API_HASH='test', TG_FORWARD_GROUP='-1001234', VK_TOKEN='test')
        with patch.dict(os.environ, environment):
            spec.loader.exec_module(self.module)
        self.module.DB_PATH = str(Path(self.tmp.name) / 'scanner.db')
        self.module.SEEN_PROMOS = set()
        self.module.init_db()
        self.scanner = self.module.TwitchScanner(Queue())
        self.scanner.tg_client = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(id=77)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_betboom_cooldown_shared_by_all_sources(self):
        def seen(source, code, stamp):
            url = 'https://betboom.ru/freestream/' + code
            key, link = self.module.extract_betboom_raffles(url)[0]
            with patch.object(self.module.time, 'strftime', return_value='2026-12-16 ' + stamp):
                return self.module.save_raffle(source, 'betboom', link, key)

        self.assertTrue(seen('lamm1k', 'lama4143', '11:20:00'))
        self.assertFalse(seen('mariomax11', 'lama4143', '11:20:00'))
        self.assertFalse(seen('tg_sdlexcast', 'LAMA4143/?utm=abc', '11:23:00'))
        self.assertTrue(seen('tg_sdlexcast', 'lama4144', '11:23:00'))
        self.module.init_db()
        self.assertFalse(seen('tg_boltcast', 'lama4143#promo', '11:49:59'))
        self.assertTrue(seen('betbist', 'lama4143', '11:50:00'))

    def test_simultaneous_betboom_reposts(self):
        from concurrent.futures import ThreadPoolExecutor
        url = 'https://betboom.ru/freestream/lama4143'
        with ThreadPoolExecutor(max_workers=6) as pool:
            sent = list(pool.map(lambda i: self.module.save_raffle(
                str(i), 'betboom', url, 'betboom_lama4143'), range(13)))
        self.assertEqual(sum(sent), 1)

    def event(self, code='MD-T9TE-WZD4-AH5V', channel='xal9va_ot_pozitiva', author='streamer'):
        return SimpleNamespace(echo=False, content=code,
                               channel=SimpleNamespace(name=channel),
                               author=SimpleNamespace(name=author))

    def rows(self):
        db = sqlite3.connect(self.module.DB_PATH)
        try:
            return db.execute('SELECT code,channel,platform FROM promos ORDER BY id').fetchall()
        finally:
            db.close()

    def test_ocr_post_scan_state_survives_scanner_restart(self):
        key=('bandurka34',10639,(7,8))
        self.module.save_ocr_post(key)
        self.module.SEEN_OCR_POSTS=set()
        self.module.load_seen_ocr_posts_from_db()
        self.assertEqual(self.module.SEEN_OCR_POSTS,{key})

    def scanner_logs(self):
        messages = []
        while not self.scanner.msg_queue.empty():
            messages.append(self.scanner.msg_queue.get_nowait())
        return messages

    async def consume(self, reader):
        task = asyncio.create_task(reader.consume())
        try:
            await asyncio.wait_for(reader.queue.join(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_reported_codes_survive_the_irc_to_telegram_route(self):
        reader = Reader(self.scanner, 'test', {})
        fixtures = [
            ('xal9va_ot_pozitiva', 'streamer', 'MD-T9TE-WZD4-AH5V'),
            ('bandurka', '777hemarioprime777', 'md-v3o5-2j34-zjvw'),
        ]
        for channel, author, code in fixtures:
            prefix, command, args, text = parse_line(
                f'@id=example :{author}!{author}@{author}.tmi.twitch.tv PRIVMSG #{channel} :{code}')
            self.assertEqual(command, 'PRIVMSG')
            reader.receive_message(prefix, args, text)
        await self.consume(reader)
        self.assertEqual(self.rows(), [
            ('MD-T9TE-WZD4-AH5V', 'xal9va_ot_pozitiva', 'TWITCH'),
            ('MD-V3O5-2J34-ZJVW', 'bandurka', 'TWITCH'),
        ])
        sent = [call.args[1] for call in self.scanner.tg_client.send_message.await_args_list]
        self.assertIn('<code>MD-T9TE-WZD4-AH5V</code>', sent[0])
        self.assertIn('u=777hemarioprime777', sent[1])
        self.assertEqual(reader.status['twitch_messages_received'], 2)

    async def test_missing_author_still_publishes_and_success_is_deduplicated(self):
        event = self.event()
        await self.scanner.event_message(event)
        self.assertEqual(len(self.scanner.tg_client.send_message.await_args_list), 1)
        self.assertEqual(self.rows(), [('MD-T9TE-WZD4-AH5V', 'xal9va_ot_pozitiva', 'TWITCH')])
        await self.scanner.event_message(event)
        self.assertEqual(len(self.scanner.tg_client.send_message.await_args_list), 1)

    async def test_twitch_candidate_and_telegram_delivery_are_logged_without_raw_code(self):
        await self.scanner.event_message(self.event())
        logs = '\n'.join(self.scanner_logs())
        self.assertIn('[TWITCH PROMO] candidate channel=xal9va_ot_pozitiva', logs)
        self.assertIn('matched=1 new=1 duplicate=0', logs)
        self.assertIn('[TWITCH PROMO] delivered channel=xal9va_ot_pozitiva telegram_message_id=77', logs)
        diagnostic_logs = '\n'.join(line for line in logs.splitlines() if line.startswith('[TWITCH PROMO]'))
        self.assertNotIn('MD-T9TE-WZD4-AH5V', diagnostic_logs)

    async def test_duplicate_twitch_candidate_is_logged_as_already_seen(self):
        event = self.event()
        await self.scanner.event_message(event)
        self.scanner_logs()
        await self.scanner.event_message(event)
        logs = '\n'.join(self.scanner_logs())
        self.assertIn('matched=1 new=0 duplicate=1', logs)

    async def test_malformed_promo_like_chat_message_is_logged_for_review(self):
        await self.scanner.event_message(self.event(code='MD-T9TE-WZD4-AH5'))
        logs = '\n'.join(self.scanner_logs())
        self.assertIn('[TWITCH CANDIDATE REVIEW] channel=xal9va_ot_pozitiva', logs)
        self.assertIn('MD-T9TE-WZD4-AH5', logs)
        self.assertEqual(self.scanner.tg_client.send_message.await_count, 0)
        self.assertEqual(self.rows(), [])

    async def test_code_is_not_recorded_before_telegram_confirms_delivery(self):
        records_at_send = []

        async def send(*args, **kwargs):
            records_at_send.append(self.rows())
            return SimpleNamespace(id=77)

        self.scanner.tg_client.send_message = send
        event = self.event()
        await self.scanner.event_message(event)
        self.assertEqual(records_at_send, [[]])
        self.assertEqual(len(self.rows()), 1)

    async def test_failed_send_retries_and_only_then_records_deduplication(self):
        attempts = []

        async def send(*args, **kwargs):
            attempts.append(self.rows())
            if len(attempts) == 1:
                raise OSError('connection reset')
            return SimpleNamespace(id=77)

        self.scanner.tg_client.send_message = send
        event = self.event()
        with patch.object(self.module.asyncio, 'sleep', new=AsyncMock()):
            await self.scanner.event_message(event)
        self.assertEqual(attempts, [[], []])
        self.assertEqual(self.rows(), [('MD-T9TE-WZD4-AH5V', 'xal9va_ot_pozitiva', 'TWITCH')])
        self.assertIn('OSError: connection reset', '\n'.join(self.scanner_logs()))

    async def test_transient_send_failure_retries_original_promo(self):
        attempts = []

        async def send(*args, **kwargs):
            attempts.append(args[1])
            if len(attempts) == 1:
                raise OSError('connection reset')
            return SimpleNamespace(id=77)

        self.scanner.tg_client.send_message = send
        event = self.event(code='md-v3o5-2j34-zjvw', channel='bandurka', author='777hemarioprime777')
        with patch.object(self.module.asyncio, 'sleep', new=AsyncMock()):
            await self.scanner.event_message(event)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.rows(), [('MD-V3O5-2J34-ZJVW', 'bandurka', 'TWITCH')])

    async def test_platform_supervisor_restarts_failed_scanner_and_keeps_error_detail(self):
        attempts = 0
        restarted = asyncio.Event()
        messages = Queue()

        async def platform():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError('temporary IRC failure')
            restarted.set()
            await asyncio.Future()

        with patch.object(self.module.asyncio, 'sleep', new=AsyncMock()):
            task = asyncio.create_task(
                self.module.supervise_platform('TWITCH', platform, messages))
            try:
                await asyncio.wait_for(restarted.wait(), 1)
                self.assertEqual(attempts, 2)
                self.assertIn('RuntimeError: temporary IRC failure', messages.get_nowait())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


    async def test_vsevkusno_plain_case_url_and_logs(self):
        from telethon.extensions.html import parse
        url = 'https://magic-drop.win/case/bloody'
        event = self.event('MD-J763-6N1L-72F4 ' + url, 'vsevkusno', 'vsevkusno')
        with patch.object(self.module.time, 'strftime', return_value='2026-12'):
            await self.scanner.event_message(event)
        text, entities = parse(self.scanner.tg_client.send_message.await_args.args[1])
        links = [e.url for e in entities if hasattr(e, 'url')]
        self.assertIn('Кровавый Кейс', text)
        self.assertIn(url, links)
        self.assertIn('https://lurkology.com/logs?c=vsevkusno&u=vsevkusno&d=2026-12', links)

    async def test_cloud_group_queue_deduplicates_while_offline(self):
        q = self.scanner.outbox
        q.persist = AsyncMock()
        q.send = AsyncMock()
        link = 'https://raffles.caser.gg/wise/r/ABCD1234'
        wheel = 'https://betboom.ru/freestream/lama4143'
        for source in ('foo', 'bar'):
            await self.scanner.event_message(self.event(link + ' ' + wheel, source))
            await self.scanner.event_message(self.event(channel=source))
        await q.flush()
        self.assertEqual(q.send.await_count, 3)
        self.assertEqual(q.status['group_pending'], 0)
        self.assertTrue(any(link in call.args[0] for call in q.send.await_args_list))
        self.assertTrue(any(wheel in call.args[0] for call in q.send.await_args_list))
        self.assertTrue(any('MD-T9TE-WZD4-AH5V' in call.args[0] for call in q.send.await_args_list))

    async def test_two_raffles_one_message(self):
        from telethon.extensions.html import parse
        from bot import classify
        text = 'ACTION КОЛЕСО UPGRADER -> https://raffles.upgrader.best/r/8U37RD | КОЛЕСО CASER -> https://raffles.caser.one/iceicell'
        await self.scanner.event_message(self.event(text, 'iceicell'))
        sent = self.scanner.tg_client.send_message
        sent.assert_awaited_once()
        body, entities = parse(sent.await_args.args[1])
        self.assertEqual(classify(body), {'upgrader','caser'})
        self.assertEqual(len([e for e in entities if hasattr(e,'url')]),3)
        await self.scanner.event_message(self.event(text,'iceicell'))
        sent.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
