import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from bot import Store, Bot
from admin import Admin

class BanTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'db')
  self.bot=Bot('fake',self.store,-1,[1]);self.bot.api=AsyncMock();self.admin=Admin(self.bot,{}, {875615377});self.bot.admin=self.admin
 def tearDown(self):
  self.store.db.close();self.tmp.cleanup()
 def cb(self,data,owner=875615377):
  return {'callback_query':{'id':'click','from':{'id':owner},'message':{'message_id':5,'chat':{'id':owner,'type':'private'}},'data':data}}
 async def test_ban_blocks_queue_old_buttons_and_restart(self):
  self.store.all_on(10);self.store.enqueue(-1,1,{'betboom'});row=self.store.pending()[0]
  self.store.set_banned(10,True)
  self.assertFalse(self.store.still_wanted(row));self.assertEqual(self.store.pending(),[])
  self.store.all_on(10);self.store.toggle(10,'betboom')
  await self.bot.update(self.cb('all',10));self.store.enqueue(-1,2,{'betboom'})
  self.assertEqual(self.store.pending(),[]);self.assertEqual(self.store.preferences(10),set())
  other=Store(self.store.path);self.assertTrue(other.is_banned(10));other.db.close()
  self.store.set_banned(10,False);self.assertEqual(self.store.preferences(10),set())
  self.store.toggle(10,'betboom');self.store.enqueue(-1,3,{'betboom'});self.assertEqual(len(self.store.pending()),1)
 async def test_owner_confirmation_and_unauthorized(self):
  self.store.ensure_user(10)
  await self.bot.update(self.cb('adm:ban:10:0',2));self.assertFalse(self.store.is_banned(10))
  await self.bot.update(self.cb('adm:ban:10:0'));self.assertFalse(self.store.is_banned(10))
  data=self.bot.api.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['callback_data']
  await self.bot.update(self.cb(data));self.assertTrue(self.store.is_banned(10))
  await self.bot.update(self.cb(data));self.assertTrue(self.store.is_banned(10))
 async def test_owner_cannot_be_banned(self):
  self.store.ensure_user(875615377)
  await self.bot.update(self.cb('adm:ban:875615377:0'))
  self.assertFalse(self.store.is_banned(875615377));self.assertNotEqual(self.admin.ui_state(875615377).get('mode'),'ban')
 async def test_users_pagination_and_profile(self):
  for i in range(25):self.store.ensure_user(i+100)
  await self.bot.update({'message':{'message_id':1,'chat':{'id':10,'type':'private'},'from':{'id':10,'first_name':'Test','username':'testuser'},'text':'/start'}})
  await self.bot.update(self.cb('adm:users:1'))
  self.assertIn('2 / 3',self.bot.api.call_args.kwargs['text'])
  await self.bot.update(self.cb('adm:user:10:0'))
  self.assertIn('@testuser',self.bot.api.call_args.kwargs['text'])
