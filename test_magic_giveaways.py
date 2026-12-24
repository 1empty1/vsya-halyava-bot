import tempfile, unittest, sqlite3
from pathlib import Path
from unittest.mock import AsyncMock
from magic_giveaways import extract, GiveawayQueue

class GiveawayTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'scanner.db'
 def tearDown(self):self.tmp.cleanup()
 def test_parser(self):
  url='https://magic-drop.win/giveaway/marklinck/8202cf'
  self.assertEqual(extract(url+'?utm=x '+url+'/#x'),[('marklinck/8202cf',url)])
  self.assertEqual(extract('https://evil.magic-drop.win/giveaway/a/abc https://magic-drop.win.evil/giveaway/a/abc https://magic-drop.win/giveaway/a'),[])
  self.assertEqual(len(extract(url+' https://magic-drop.win/giveaway/marklinck/8202cg')),2)
 def test_concurrent_sources_enqueue_once(self):
  from concurrent.futures import ThreadPoolExecutor
  q=GiveawayQueue(self.path)
  with ThreadPoolExecutor(8) as pool:
   result=list(pool.map(lambda i:q.enqueue('https://magic-drop.win/giveaway/x/123','TWITCH',str(i)),range(8)))
  self.assertEqual(sum(result),1)
 def test_scanner_routes_include_hidden_links(self):
  import ast
  tree=ast.parse(Path(__file__).with_name('scanner_cloud.py').read_text(encoding='utf-8-sig'))
  calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='enqueue' and 'magic_giveaways' in ast.unparse(n.func)]
  self.assertEqual(len(calls),3)
  self.assertEqual({n.args[1].value for n in calls}, {'TWITCH','TELEGRAM','KICK'})
  self.assertTrue(any('link_src' in ast.unparse(n) for n in calls))
  telegram=next(n for n in calls if isinstance(n.args[1],ast.Constant) and n.args[1].value=='TELEGRAM')
  self.assertIn('telegram_buttons',ast.unparse(telegram))
 def test_private_channel_giveaway_source(self):
  import ast
  tree=ast.parse(Path(__file__).with_name('scanner_cloud.py').read_text(encoding='utf-8-sig'))
  calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='enqueue' and 'magic_giveaways' in ast.unparse(n.func)]
  call=next(n for n in calls if isinstance(n.args[1],ast.Constant) and n.args[1].value=='TELEGRAM')
  expr=compile(ast.Expression(call.args[2]),'<source>','eval')
  self.assertEqual(eval(expr,{},dict(chat_username=None,chat_title='Private',chat_id='-1003272456331')),'Private')
  self.assertEqual(eval(expr,{},dict(chat_username=None,chat_title=None,chat_id='-1003272456331')),'-1003272456331')
 async def test_cross_source_restart_dedup_and_new_id(self):
  q=GiveawayQueue(self.path);url='https://magic-drop.win/giveaway/marklinck/8202cf'
  self.assertEqual(q.enqueue(url,'TWITCH','one'),1)
  self.assertEqual(q.enqueue(url+'?utm=tg','TELEGRAM','two'),0)
  send=AsyncMock();save=AsyncMock();await q.deliver_one(send,save)
  self.assertEqual(send.await_count,1)
  q=GiveawayQueue(self.path)
  self.assertEqual(q.enqueue(url,'TELEGRAM','three'),0)
  self.assertEqual(q.enqueue(url.replace('8202cf','8202dd'),'TELEGRAM','three'),1)
 async def test_failed_delivery_retries_same_random_id(self):
  q=GiveawayQueue(self.path);q.enqueue('https://magic-drop.win/giveaway/x/123','TWITCH','one')
  send=AsyncMock(side_effect=[RuntimeError('network'),None]);save=AsyncMock()
  with self.assertRaises(RuntimeError):await q.deliver_one(send,save)
  await GiveawayQueue(self.path).deliver_one(send,save)
  self.assertEqual(send.await_args_list[0],send.await_args_list[1])
  self.assertFalse(await q.deliver_one(send,save))
 async def test_checkpoint_before_send(self):
  q=GiveawayQueue(self.path);q.enqueue('https://magic-drop.win/giveaway/x/123','TELEGRAM','one')
  send=AsyncMock();save=AsyncMock(side_effect=RuntimeError('database'))
  with self.assertRaises(RuntimeError):await q.deliver_one(send,save)
  send.assert_not_awaited()
 async def test_category(self):
  from bot import classify,is_scanner_post
  q=GiveawayQueue(self.path);q.enqueue('https://magic-drop.win/giveaway/x/123','TELEGRAM','one')
  send=AsyncMock();await q.deliver_one(send,AsyncMock());from feed import parse_queue
  text=parse_queue(send.call_args.args[0])[0]
  self.assertTrue(is_scanner_post(text));self.assertEqual(classify(text),{'magicdrop'})
