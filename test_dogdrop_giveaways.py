import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from dogdrop_giveaways import extract, GiveawayQueue


class DogdropGiveawayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'scanner.db'

    def tearDown(self):
        self.temp.cleanup()

    def test_extracts_unique_ids_from_only_the_exact_dogdrop_domain(self):
        url = 'https://dogdrop.io/?g=4x4itq3e'
        self.assertEqual(extract(f'{url} {url}&src=twitch'), [('4x4itq3e', url)])
        self.assertEqual(extract('https://evil.dogdrop.io/?g=bad https://dogdrop.io.evil/?g=bad https://dogdrop.io/path?g=bad'), [])

    def test_deduplicates_same_id_across_platforms_and_restarts(self):
        queue = GiveawayQueue(self.path)
        url = 'https://dogdrop.io/?g=4x4itq3e'
        self.assertEqual(queue.enqueue(url, 'TWITCH', 'streamer'), 1)
        self.assertEqual(queue.enqueue(url, 'TELEGRAM', 'channel'), 0)
        queue = GiveawayQueue(self.path)
        self.assertEqual(queue.enqueue('https://dogdrop.io/?g=next-id', 'TELEGRAM', 'channel'), 1)

    async def test_failed_delivery_retries_with_same_telegram_random_id(self):
        queue = GiveawayQueue(self.path)
        queue.enqueue('https://dogdrop.io/?g=4x4itq3e', 'TWITCH', 'streamer')
        send = AsyncMock(side_effect=[RuntimeError('temporary'), None])
        save = AsyncMock()
        with self.assertRaises(RuntimeError):
            await queue.deliver_one(send, save)
        await GiveawayQueue(self.path).deliver_one(send, save)
        self.assertEqual(send.await_args_list[0], send.await_args_list[1])
        self.assertFalse(await queue.deliver_one(send, save))

    def test_scanner_queues_twitch_and_telegram_sources(self):
        tree = ast.parse(Path(__file__).with_name('scanner_cloud.py').read_text(encoding='utf-8-sig'))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == 'enqueue'
                 and 'dogdrop_giveaways' in ast.unparse(node.func)]
        self.assertEqual(len(calls), 2)
        self.assertEqual({node.args[1].value for node in calls}, {'TWITCH', 'TELEGRAM'})
        self.assertTrue(any('link_src' in ast.unparse(node) for node in calls))

    def test_dogdrop_category_is_independently_opt_in(self):
        from bot import Store, classify
        store = Store(self.path)
        try:
            self.assertEqual(classify('🎁 РОЗЫГРЫШ | TELEGRAM\n🎯 DogDrop\nhttps://dogdrop.io/?g=4x4itq3e'), {'dogdrop'})
            store.ensure_user(1)
            self.assertNotIn('dogdrop', store.preferences(1))
            store.toggle(1, 'dogdrop')
            self.assertIn('dogdrop', store.preferences(1))
        finally:
            store.db.close()


if __name__ == '__main__':
    unittest.main()
