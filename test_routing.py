import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from bot import Bot, Store


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name)/'bot.db')
        self.bot = Bot('test-token', self.store, -100, [123])
        self.bot.api = AsyncMock(return_value={})

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def post(self, chat=-100, sender=123, text=None):
        return {'message': {'message_id': 5, 'chat': {'id': chat, 'type': 'supergroup'},
                            'from': {'id': sender}, 'text': text or '🎁 РОЗЫГРЫШ | TELEGRAM\n🎯 BetBoom\nhttps://betboom.ru/freestream/abc'}}

    async def test_source_and_sender(self):
        self.store.toggle(99, 'betboom')
        await self.bot.update(self.post(sender=456))
        await self.bot.update(self.post(chat=-200))
        await self.bot.update(self.post(text='BetBoom купон от пользователя'))
        self.assertEqual(self.store.pending(), [])
        await self.bot.update(self.post())
        self.assertEqual(len(self.store.pending()), 1)
        self.bot.api.assert_not_called()  # Never publish anything back into source group.

    async def test_start_does_not_opt_in(self):
        await self.bot.update({'message': {'message_id': 1, 'chat': {'id': 99, 'type': 'private'}, 'text': '/start'}})
        self.assertEqual(self.store.preferences(99), set())
        self.assertEqual(self.bot.api.call_args.kwargs['chat_id'], 99)

    async def test_callback_replay(self):
        update = {'callback_query': {'id': 'abc', 'from': {'id': 99}, 'data': 'toggle:caser',
                                     'message': {'message_id': 1, 'chat': {'id': 99, 'type': 'private'}}}}
        await self.bot.update(update)
        await self.bot.update(update)
        self.assertEqual(self.store.preferences(99), {'caser'})

    async def test_stop(self):
        self.store.all_on(99)
        await self.bot.update({'message': {'message_id': 1, 'chat': {'id': 99, 'type': 'private'}, 'text': '/stop'}})
        self.assertEqual(self.store.preferences(99), set())

    async def test_edited_post_not_resent(self):
        self.store.all_on(99)
        first = self.post()
        await self.bot.update(first)
        await self.bot.update({'edited_message': first['message']})
        self.assertEqual(len(self.store.pending()), 1)

    async def test_unknown_category_ignored(self):
        self.store.all_on(99)
        await self.bot.update(self.post(text='✈️ TELEGRAM | тест\nНичего не найдено'))
        self.assertEqual(self.store.pending(), [])


if __name__ == '__main__':
    unittest.main()

class CombinedDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_pair_after_restart(self):
        from feed import raffle_posts
        from telethon.extensions.html import parse
        items = [{'site':'Upgrader','url':'https://raffles.upgrader.best/r/abc'},
                 {'site':'Caser','url':'https://raffles.caser.one/test'}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'bot.db'
            store = Store(path)
            for uid, key in [(1,'upgrader'),(2,'caser'),(3,'upgrader'),(3,'caser'),(4,'dogdrop'),(5,'caser'),(5,'upgrader')]:
                store.toggle(uid,key)
            bot = Bot('fake',store,-100,[123])
            for i, platform in enumerate(('TWITCH','TELEGRAM')):
                raw, = raffle_posts(items,platform,'tester' if not i else '🔥 Тест & Ко','https://t.me/tester/1')
                text, entities = parse(raw)
                links = [dict(type='text_link',url=e.url,offset=e.offset,length=e.length) for e in entities if hasattr(e,'url')]
                update = {'message':{'chat':{'id':-100,'type':'supergroup'},'message_id':i+1,'text':text,'entities':links,'from':{'id':123}}}
                await bot.update(update)
                await bot.update(update)
            store.db.close()
            store = Store(path)
            bot = Bot('fake',store,-100,[123])
            bot.api = AsyncMock()
            store.toggle(5,'caser')
            self.assertEqual(len(store.pending()),8)
            for row in store.pending():
                await bot.send_delivery(row)
                call = bot.api.await_args
                uid = row['user_id']
                self.assertNotEqual(uid,4)
                if uid==3:
                    self.assertEqual(call.args[0],'copyMessage')
                else:
                    self.assertEqual(call.args[0],'sendMessage')
                    self.assertIn(items[int(uid==2)]['url'],call.kwargs['text'])
                    self.assertNotIn(items[int(uid!=2)]['url'],call.kwargs['text'])
                    self.assertIn('https://t.me/tester/1' if row['message_id']==2 else 'https://twitch.tv/tester',call.kwargs['text'])
            store.db.close()
