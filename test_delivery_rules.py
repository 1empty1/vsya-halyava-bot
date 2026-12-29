import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import delivery_rules as rules
from bot import Bot, Store
from raffle_delivery import Outbox


def flags(owner=False, group=False, subscribers=False):
    return dict(owner=owner, group=group, subscribers=subscribers)


class AudienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / 'state.db')
        self.addCleanup(self.store.db.close)
        self.store.harry_free_id = 1
        self.store.ensure_user(1)
        self.store.all_on(2)
        self.store.all_on(3)
        self.store.set_banned(3, True)
        self.store.all_on(4)
        self.store.stop(4)
        self.store.all_on(-1)

    def select(self, key, value):
        old = rules.audience(self.store, key)
        if old != value:
            rules.save(self.store, key, value, old)

    def test_all_combinations_and_replay(self):
        for key in sorted(rules.RULES):
            for bits in itertools.product([False, True], repeat=3):
                value = flags(*bits)
                self.select(key, value)
                self.assertEqual(rules.audience(self.store, key), value)
                self.assertEqual(rules.group_on(self.store, key), value['group'])
                kwargs = {'harry_rule': key} if key in rules.HARRY else {}
                body = {'magic_raffle': '🎁 <b>MagicDrop · Розыгрыш</b>',
                        'caser_wheel': '🎁 РОЗЫГРЫШ | Caser\n🎡 Обычное колесо\n'}.get(key, key)
                args = (str((key, bits)), body, {rules.category(key)})
                self.store.enqueue_generated(*args, **kwargs)
                rows = self.store.pending()
                self.assertEqual([r['user_id'] for r in rows],
                                 ([1] if value['owner'] else []) + ([2] if value['subscribers'] else []))
                for row in rows:
                    self.assertTrue(self.store.still_wanted(row))
                    self.store.finish(row['id'], 'sent')
                self.assertEqual(self.store.enqueue_generated(*args, **kwargs), 0)

    def test_owner_dedup_restart_and_retry(self):
        self.store.all_on(1)
        self.select('magic_raffle', flags(True, True, True))
        self.select('magicdrop', flags())
        self.store.enqueue(-10, 8, {'magicdrop'}, text='🎁 MagicDrop · Розыгрыш\n')
        self.store.enqueue(-10, 9, {'magicdrop'}, text='🪄 MagicDrop · Промокоды\n')
        rows = self.store.pending()
        self.assertEqual([(r['user_id'], r['message_id']) for r in rows], [(1, 8), (2, 8)])
        other = Store(self.store.path)
        self.addCleanup(other.db.close)
        other.harry_free_id = 1
        self.assertEqual(rules.audience(other, 'magic_raffle'), flags(True, True, True))
        self.select('magic_raffle', flags(owner=True))
        self.assertEqual([other.still_wanted(r) for r in rows], [True, False])
        self.store.stop(1)
        self.assertFalse(other.still_wanted(rows[0]))

    async def test_combined_post_never_expands_on_retry(self):
        self.select('upgrader', flags(True, True))
        self.select('caser', flags(False, True, True))
        variants = {'upgrader': 'UP', 'caser': 'CS'}
        self.store.enqueue(-10, 7, variants.keys(), variants)
        self.select('upgrader', flags(True, True, True))
        self.select('caser', flags(True, True, True))
        bot = Bot('test', self.store, -10, [42])
        bot.api = AsyncMock()
        for row in self.store.pending():
            await bot.send_delivery(row)
        self.assertEqual([v.kwargs['text'] for v in bot.api.await_args_list], ['UP', 'CS'])

    async def test_cs2gold_group_and_subscriptions(self):
        send = AsyncMock()
        outbox = Outbox(None, send, group_enabled=lambda key: rules.group_on(self.store, key),
                        personal_enqueue=lambda b,c,k: self.store.enqueue_generated(k,b,c))
        await outbox.cs2gold('test', -8)
        send.assert_awaited_once_with('test', -8)
        self.assertFalse(self.store.pending())
        self.select('cs2gold', flags(True, False, True))
        await outbox.cs2gold('test', -9)
        await outbox.cs2gold('test', -9)
        send.assert_awaited_once()
        self.assertEqual([r['user_id'] for r in self.store.pending()], [1, 2])

    def test_reject_invalid_or_stale_rule(self):
        previous = rules.audience(self.store, 'caser')
        for v in [None, {}, {'owner': True}, flags(group=1), dict(flags(), extra=False)]:
            with self.assertRaises(ValueError):
                rules.save(self.store, 'caser', v, previous)
        rules.save(self.store, 'caser', flags(group=True), previous)
        with self.assertRaises(ValueError):
            rules.save(self.store, 'caser', flags(owner=True), previous)
        self.assertFalse(rules.group_on(self.store, 'caser_wheel'))
