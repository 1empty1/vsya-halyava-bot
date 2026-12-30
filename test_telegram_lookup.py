import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telegram_runtime import ChatResolver

class LookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_embedded_chat_needs_no_request(self):
        resolver=ChatResolver(retry_delay=0)
        chat=SimpleNamespace(id=123,username='source')
        event=SimpleNamespace(chat_id=-1000000000123,chat=chat,get_chat=AsyncMock())
        self.assertIs(await resolver.resolve(event),chat)
        event.get_chat.assert_not_awaited()
        missing=SimpleNamespace(chat_id=event.chat_id,chat=None,get_chat=AsyncMock(side_effect=ValueError('RPC failed')))
        self.assertIs(await resolver.resolve(missing),chat)
        missing.get_chat.assert_not_awaited()

    async def test_rpc_failure_retries_same_event(self):
        resolver=ChatResolver(retry_delay=0)
        chat=SimpleNamespace(id=123)
        event=SimpleNamespace(chat_id=123,chat=None,get_chat=AsyncMock(side_effect=[ValueError('Request unsuccessful'),chat]))
        self.assertIs(await resolver.resolve(event),chat)
        self.assertEqual(event.get_chat.await_count,2)

    async def test_one_lookup_for_simultaneous_same_channel(self):
        resolver=ChatResolver(retry_delay=0)
        chat=SimpleNamespace(id=123)
        async def fetch():
            await asyncio.sleep(.01)
            return chat
        event=SimpleNamespace(chat_id=123,chat=None,get_chat=AsyncMock(side_effect=fetch))
        values=await asyncio.gather(resolver.resolve(event),resolver.resolve(event))
        self.assertEqual(values,[chat,chat])
        self.assertEqual(event.get_chat.await_count,1)

    async def test_cancellation_stops_retry(self):
        resolver=ChatResolver(retry_delay=60)
        event=SimpleNamespace(chat_id=123,chat=None,get_chat=AsyncMock(side_effect=ValueError()))
        task=asyncio.create_task(resolver.resolve(event))
        await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task


class PriorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_push_history_and_edit(self):
        from datetime import datetime, timezone, timedelta
        from unittest.mock import patch
        from telegram_runtime import priority_history
        now = datetime.now(timezone.utc)
        channel = SimpleNamespace(broadcast=True, username='deldaet')
        resolver = SimpleNamespace(cache={5:channel})
        def post(n, age, edit=None):
            return SimpleNamespace(id=n, chat_id=5, date=now-timedelta(seconds=age), edit_date=edit)
        page = [post(1999,1),post(1998,3),post(1997,90)]
        edited = [page[0],post(1998,3,now)]
        get = AsyncMock(side_effect=[page,page,edited])
        client = SimpleNamespace(is_connected=lambda:True,get_messages=get)
        handler = AsyncMock()
        with patch('telegram_runtime.asyncio.sleep',side_effect=[None,None,asyncio.CancelledError]):
            with self.assertRaises(asyncio.CancelledError):
                await priority_history(client,resolver,lambda c:True,handler,
                                       lambda m:m.id!=1999,{'telegram':'online'})
        self.assertEqual([call.args[0].message.id for call in handler.await_args_list],[1998,1998])
        self.assertTrue(handler.await_args.args[0].from_history)
        get.assert_awaited_with(channel,limit=3)

    async def test_cancelled_history_request_resumes_after_reconnect(self):
        from unittest.mock import patch
        from telegram_runtime import priority_history
        get = AsyncMock(side_effect=[asyncio.CancelledError(), []])
        client = SimpleNamespace(is_connected=lambda:True, get_messages=get)
        resolver = SimpleNamespace(cache={5:SimpleNamespace(broadcast=True, username='deldaet')})
        with patch('telegram_runtime.asyncio.sleep', side_effect=[None, asyncio.CancelledError]):
            with self.assertRaises(asyncio.CancelledError):
                await priority_history(client, resolver, lambda c:True, AsyncMock(), bool, {'telegram':'online'})
        self.assertEqual(get.await_count, 2)

    async def test_flood_wait_and_disabled(self):
        from unittest.mock import patch
        from telegram_runtime import priority_history
        exc = RuntimeError()
        exc.seconds = 80
        client = SimpleNamespace(is_connected=lambda:True,get_messages=AsyncMock(side_effect=exc))
        resolver = SimpleNamespace(cache={5:SimpleNamespace(broadcast=True,username='deldaet')})
        for enabled in (False,True):
            with patch('telegram_runtime.asyncio.sleep',side_effect=asyncio.CancelledError) as delay:
                with self.assertRaises(asyncio.CancelledError):
                    await priority_history(client,resolver,lambda c:enabled,AsyncMock(),bool,{'telegram':'online'})
                self.assertEqual(client.get_messages.await_count,int(enabled))
                if enabled:
                    self.assertGreater(delay.await_args.args[0],80)

    def test_index_handles_external_and_admin_changes(self):
        import sqlite3, tempfile
        from contextlib import closing
        from telegram_runtime import SourceIndex
        with tempfile.TemporaryDirectory() as d, closing(sqlite3.connect(d+'/test.db')) as db:
            db.execute('CREATE TABLE channels(name TEXT)')
            db.executemany('INSERT INTO channels VALUES(?)',[(str(i),) for i in range(482)])
            db.commit()
            loads = []
            def load():
                loads.append(1)
                return [r[0] for r in db.execute('SELECT name FROM channels')]
            index = SourceIndex(db, load, lambda name:[name])
            for _ in range(1000):
                self.assertEqual(len(index.current()),482)
            self.assertEqual(len(loads),1)
            db.execute("DELETE FROM channels WHERE name='1'")
            db.commit()
            self.assertNotIn('1',index.current())
            with closing(sqlite3.connect(d+'/test.db')) as other, other:
                other.execute("INSERT INTO channels VALUES('new')")
            self.assertIn('new',index.current())
