import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from bot import Bot, Store
from admin import Admin, normalize_channel

class AdminTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name)/'bot.db')
        self.bot = Bot('fake', self.store, -100, [1])
        self.bot.api = AsyncMock()
        self.admin = Admin(self.bot, {}, {875615377})
        self.bot.admin = self.admin
    def tearDown(self):
        if self.admin.app.get('scanner_store'):
            self.admin.app['scanner_store'].db.close()
        self.store.db.close()
        self.tmp.cleanup()
    async def test_private_invite_checks_title_type_price_and_membership(self):
        from types import SimpleNamespace
        from telethon.tl.types import ChatInviteAlready
        scanner = Store(Path(self.tmp.name)/'invite.db')
        scanner.db.execute('CREATE TABLE channels(name TEXT,platform TEXT)')
        client = AsyncMock()
        client.is_connected = lambda: True
        self.admin.app.update(scanner_store=scanner, scanner_telegram_client=client,
                              scanner_checkpoint=AsyncMock(), scanner_status={})
        join = self.admin.join_invited_channel
        for title,broadcast,price in [('Wrong',True,None),('Test',False,None),('Test',True,1)]:
            client.return_value = SimpleNamespace(title=title, broadcast=broadcast, subscription_pricing=price)
            with self.assertRaises(ValueError):
                await join('ExampleToken', 'Test')
        self.assertEqual(client.await_count,3)
        channel = SimpleNamespace(title='Test', broadcast=True, id=12345678, username=None)
        member = ChatInviteAlready(channel)
        client.side_effect = [channel, None, member, None, member, None]
        for _ in range(2):
            self.assertEqual(await join('ExampleToken', 'Test'), {'member':True,'channel':'12345678'})
        self.assertEqual(scanner.db.execute('SELECT count(*) FROM channels').fetchone()[0],1)

    async def test_invite_checks_channel_and_dialog_when_membership_is_hidden(self):
        from types import SimpleNamespace
        from telethon import errors
        from telethon.tl.types import ChatInviteAlready, InputPeerChannel
        scanner = Store(Path(self.tmp.name)/'private.db')
        scanner.db.execute('CREATE TABLE channels(name TEXT,platform TEXT)')
        client = AsyncMock()
        client.is_connected = lambda: True
        client.get_input_entity.return_value = InputPeerChannel(12345678, 101)
        self.admin.app.update(scanner_store=scanner, scanner_telegram_client=client,
                              scanner_checkpoint=AsyncMock(), scanner_status={})
        channel = SimpleNamespace(title='Test', broadcast=True, id=12345678, username=None, left=False)
        for dialogs in ([], [SimpleNamespace(peer=SimpleNamespace(channel_id=12345678))]):
            client.side_effect = [ChatInviteAlready(channel),errors.UserNotParticipantError(None),
                                  SimpleNamespace(chats=[channel]),SimpleNamespace(dialogs=dialogs)]
            check = self.admin.join_invited_channel('ExampleToken', 'Test')
            if dialogs:
                self.assertTrue((await check)['member'])
            else:
                with self.assertRaises(ValueError):
                    await check
                self.assertEqual(scanner.db.execute('SELECT count(*) FROM channels').fetchone()[0],0)

    async def test_non_admin_cannot_enqueue(self):
        await self.bot.update({'message': {'message_id': 1, 'from': {'id': 2}, 'chat': {'id': 2, 'type': 'private'}, 'text': '/addtg example'}})
        self.assertEqual(self.admin.jobs(), [])
    async def test_spoofed_sender_cannot_enqueue(self):
        await self.bot.update({'message': {'message_id': 1, 'from': {'id': 2}, 'chat': {'id': 875615377, 'type': 'private'}, 'text': '/addtg example'}})
        self.assertEqual(self.admin.jobs(), [])
    async def test_admin_queues_once_for_repeated_update(self):
        m={'message_id': 10, 'from': {'id': 875615377}, 'chat': {'id': 875615377, 'type': 'private'}, 'text': '/addtg https://t.me/Example'}
        await self.bot.update({'message':m}); await self.bot.update({'message':m})
        jobs=self.admin.jobs()
        self.assertEqual(len(jobs),1)
        self.assertEqual((jobs[0]['name'],jobs[0]['platform']),('example','TELEGRAM'))
    async def test_groups_cannot_admin(self):
        await self.bot.update({'message': {'message_id': 1, 'from': {'id': 875615377}, 'chat': {'id': -200, 'type': 'group'}, 'text': '/addtg example'}})
        self.assertEqual(self.admin.jobs(), [])

    async def test_group_delivery_switch_persists(self):
        cb = {'id':'switch-1','from':{'id':875615377},
              'message':{'message_id':20,'chat':{'id':875615377,'type':'private'}},
              'data':'adm:group:upgrader'}
        await self.bot.update({'callback_query': cb})
        self.assertEqual(self.store.get('group_delivery:upgrader'), '1')
        await self.bot.update({'callback_query': {**cb, 'id':'switch-2'}})
        self.assertEqual(self.store.get('group_delivery:upgrader'), '0')

    async def test_duplicate_pending_source_not_enqueued(self):
        for mid, name in [(80, '@Example'), (81, 'https://t.me/example')]:
            await self.bot.update({'message': {'message_id': mid, 'from': {'id':875615377}, 'chat': {'id':875615377,'type':'private'}, 'text':'/addtg '+name}})
        self.assertEqual(len(self.admin.jobs()), 1)
        self.assertIn('очереди', self.bot.api.call_args.kwargs['text'])

    async def test_legacy_existing_source_skips_network_and_saves_retry(self):
        from types import SimpleNamespace
        scanner = Store(Path(self.tmp.name)/'scanner.db')
        self.addCleanup(scanner.db.close)
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        scanner.db.execute("INSERT INTO channels(name,platform) VALUES('https://t.me/Example','TELEGRAM')")
        scanner.db.commit()
        save = AsyncMock(side_effect=[RuntimeError('temporary checkpoint failure'), None])
        self.admin.app.update(scanner_store=scanner, scanner_checkpoint=SimpleNamespace(save=save))
        row = {'action':'add','platform':'TELEGRAM','name':'example'}
        with self.assertRaises(RuntimeError):
            await self.admin.apply(row)
        result = await self.admin.apply(row)
        self.assertIn('Уже добавлен', result)
        self.assertEqual(save.await_count, 2)
        self.assertEqual(scanner.db.execute('SELECT count(*) FROM channels').fetchone()[0],1)
    async def test_invalid_input_not_queued(self):
        await self.bot.update({'message': {'message_id': 1, 'from': {'id': 875615377}, 'chat': {'id': 875615377, 'type': 'private'}, 'text': '/addtg https://evil.example/test'}})
        self.assertEqual(self.admin.jobs(), [])
    def test_normalization(self):
        self.assertEqual(normalize_channel('https://www.twitch.tv/Some_Name','TWITCH'),'some_name')
        self.assertEqual(normalize_channel('@Example','TELEGRAM'),'example')
        for value in ('https://t.me/+secret','https://t.me/example/99','https://t.me.evil/test','a b'):
            with self.assertRaises(ValueError): normalize_channel(value,'TELEGRAM')

    def test_database_duplicate_migration_preserves_backup_and_platforms(self):
        import sqlite3
        from admin import migrate_channel_duplicates
        db = self.store.db
        db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        db.executemany('INSERT INTO channels(name,platform) VALUES(?,?)', [('strogo','TWITCH'),('StRoGo','TWITCH'),('strogo','TELEGRAM')])
        db.commit()
        self.assertEqual(migrate_channel_duplicates(db),1)
        self.assertEqual(migrate_channel_duplicates(db),0)
        self.assertEqual(db.execute('SELECT count(*) FROM channels').fetchone()[0],2)
        self.assertEqual(db.execute('SELECT name FROM channel_duplicates_backup').fetchone()[0],'StRoGo')
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO channels(name,platform) VALUES('STROGO','TWITCH')")

    async def test_telegram_add_saved_and_idempotent(self):
        from types import SimpleNamespace
        scanner = Store(Path(self.tmp.name)/'scanner.db')
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        client = AsyncMock()
        client.is_connected = lambda: True
        client.get_entity.return_value = SimpleNamespace(id=123, broadcast=True,username='Example')
        checkpoint = SimpleNamespace(save=AsyncMock())
        self.admin.app.update(scanner_store=scanner,scanner_telegram_client=client,scanner_checkpoint=checkpoint)
        row={'name':'example','platform':'TELEGRAM','action':'add'}
        await self.admin.apply(row)
        await self.admin.apply(row)
        self.assertEqual(scanner.db.execute('SELECT name FROM channels').fetchall()[0][0], 'example')
        self.assertEqual(scanner.db.execute('SELECT count(*) FROM channels').fetchone()[0],1)
        checkpoint.save.assert_awaited()
        scanner.db.close()

    async def test_verified_twitch_sync_is_idempotent(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        scanner = Store(Path(self.tmp.name)/'sync.db')
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        scanner.db.executemany("INSERT INTO channels(name,platform) VALUES(?,'TWITCH')",
                               [('old',), ('duplicate',), ('current',)])
        scanner.db.commit()
        session = MagicMock()
        response = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        entries = [{'old':'old','login':'new','id':'11'},
                   {'old':'duplicate','login':'current','id':'12'},
                   {'login':'other','id':'13'}]
        replies = [{'data':{'user':{'login':x['login'], 'id':x['id']}}} for x in entries]
        response.json = AsyncMock(return_value=replies + [{'data':{'users':[None, None]}}])
        self.admin.app.update(scanner_store=scanner, session=session,
                              scanner_checkpoint=SimpleNamespace(save=AsyncMock()))
        await self.admin.sync_twitch(entries)
        await self.admin.sync_twitch(entries)
        self.assertEqual([r[0] for r in scanner.db.execute('SELECT name FROM channels ORDER BY id')],
                         ['new', 'current', 'other'])
        with self.assertRaises(ValueError):
            await self.admin.sync_twitch([dict(entries[0], login='wrong'), *entries[1:]])

    async def test_delete_removes_legacy_forms_and_keeps_other_platform(self):
        scanner = Store(Path(self.tmp.name)/'scanner.db')
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        scanner.db.executemany('INSERT INTO channels(name,platform) VALUES(?,?)', [('Example','TELEGRAM'),('https://t.me/example','TELEGRAM'),('example','TWITCH')])
        scanner.db.commit()
        from types import SimpleNamespace
        self.admin.app.update(scanner_store=scanner,scanner_checkpoint=SimpleNamespace(save=AsyncMock()))
        await self.admin.apply({'name':'example','platform':'TELEGRAM','action':'delete'})
        self.assertEqual([tuple(r) for r in scanner.db.execute('SELECT name,platform FROM channels')],[('example','TWITCH')])
        scanner.db.close()

    async def test_jobs_survive_restart(self):
        await self.bot.update({'message': {'message_id': 11, 'from': {'id': 875615377}, 'chat': {'id': 875615377, 'type': 'private'}, 'text': '/addtwitch example'}})
        reopened=Store(self.store.path)
        admin=Admin(Bot('fake',reopened,-100,[1]),{}, {875615377})
        self.assertEqual(admin.jobs()[0]['name'],'example')
        reopened.db.close()

    def callback(self, data, user=875615377):
        return {'id':'click1','from':{'id':user},'data':data,'message':{'message_id':50,'chat':{'id':user,'type':'private'}}}

    async def test_button_add_requires_owner_and_accepts_followup(self):
        await self.bot.update({'callback_query':self.callback('adm:add:tg',2)})
        self.assertEqual(self.admin.jobs(),[])
        await self.bot.update({'callback_query':self.callback('adm:add:tg')})
        await self.bot.update({'message':{'message_id':51,'from':{'id':875615377},'chat':{'id':875615377,'type':'private'},'text':'https://t.me/example'}})
        self.assertEqual(self.admin.jobs()[0]['name'],'example')

    async def test_cancel_stops_text_capture(self):
        await self.bot.update({'callback_query':self.callback('adm:add:tg')})
        await self.bot.update({'callback_query':self.callback('adm:home')})
        await self.bot.update({'message':{'message_id':51,'from':{'id':875615377},'chat':{'id':875615377,'type':'private'},'text':'example'}})
        self.assertEqual(self.admin.jobs(),[])

    async def test_pages_and_delete_confirmation(self):
        scanner=Store(Path(self.tmp.name)/'scanner.db')
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        scanner.db.executemany('INSERT INTO channels(name,platform) VALUES(?,?)',[(f'channel{i:02}', 'TELEGRAM') for i in range(15)])
        scanner.db.commit();self.admin.app['scanner_store']=scanner
        await self.bot.update({'callback_query':self.callback('adm:list:tg:1')})
        payload=self.bot.api.call_args.kwargs
        self.assertIn('2 / 2',payload['text'])
        self.assertIn('channel10',str(payload['reply_markup']))
        await self.bot.update({'callback_query':self.callback('adm:pick:tg:11:1')})
        self.assertEqual(self.admin.jobs(),[])
        rows=self.bot.api.call_args.kwargs['reply_markup']['inline_keyboard']
        confirm=rows[0][0]['callback_data']
        await self.bot.update({'callback_query':self.callback(confirm)})
        await self.bot.update({'callback_query':self.callback(confirm)})
        self.assertEqual(len(self.admin.jobs()),1)
        self.assertEqual(self.admin.jobs()[0]['name'],'channel10')
        scanner.db.close()

    async def test_regular_user_still_gets_subscription_menu(self):
        await self.bot.update({'message':{'message_id':60,'from':{'id':2},'chat':{'id':2,'type':'private'},'text':'/start'}})
        self.assertIn('Выбери категории',self.bot.api.call_args.kwargs['text'])
        self.assertNotIn('adm:home',str(self.bot.api.call_args.kwargs['reply_markup']))

    async def test_numeric_telegram_group_id_is_accepted(self):
        self.assertEqual(normalize_channel('-1002434679886','TELEGRAM'), '-1002434679886')
        from types import SimpleNamespace
        scanner = Store(Path(self.tmp.name)/'group.db')
        scanner.db.execute('CREATE TABLE channels(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        scanner.db.commit()
        client = AsyncMock()
        client.is_connected = lambda: True
        client.get_entity.return_value = SimpleNamespace(id=2434679886, broadcast=False, username=None, left=False)
        checkpoint = SimpleNamespace(save=AsyncMock())
        self.admin.app.update(scanner_store=scanner, scanner_telegram_client=client, scanner_checkpoint=checkpoint)
        await self.admin.apply({'name':'-1002434679886','platform':'TELEGRAM','action':'add'})
        self.assertEqual(scanner.db.execute("SELECT name FROM channels WHERE platform='TELEGRAM'").fetchone()[0], '-1002434679886')
        client.get_entity.assert_awaited_once_with(-1002434679886)


