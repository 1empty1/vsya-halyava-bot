import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from promo_ocr import extract_codes, photos_for_message, PhotoPromos

class OCRTests(unittest.IsolatedAsyncioTestCase):
 def test_strict_codes_and_no_guessed_characters(self):
  rows=[([], 'MD-BUYS-DRQ8-JCEI', .98),([], 'MD-WM22-I3SU-IZDY', .97),([], 'MD-LOX8-T1TH-XRQ1', .99),([], 'MD-J89O-0K0H-1I1M', .95),([], 'MD-AAAA-BBBB-CCCC', .2),([], 'MD-AAAA-BBBB-CCCCD', .99)]
  self.assertEqual([x['code'] for x in extract_codes(rows)],['MD-BUYS-DRQ8-JCEI','MD-WM22-I3SU-IZDY','MD-LOX8-T1TH-XRQ1','MD-J89O-0K0H-1I1M'])
 def test_normalize_spacing_only(self):
  self.assertEqual(extract_codes([([], 'MD – ABCD - EFGH - IJKL', .99)])[0]['code'],'MD-ABCD-EFGH-IJKL')
 def test_rich_photos(self):
  p=SimpleNamespace(id=7)
  m=SimpleNamespace(photo=None,rich_message=SimpleNamespace(photos=[p]))
  self.assertEqual(photos_for_message(m),[p])
 async def test_queue_only_target_photo_and_dedup(self):
  service=PhotoPromos(None,0,set(),lambda *x:None,{})
  p=SimpleNamespace(id=7);m=SimpleNamespace(id=1,photo=p,rich_message=None)
  self.assertTrue(service.enqueue(m,100,'bandurka34','Source'))
  self.assertFalse(service.enqueue(m,100,'bandurka34','Source'))
  self.assertEqual(service.queue.qsize(),1)
 async def test_failed_send_does_not_mark_seen(self):
  seen=set();client=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('network')))
  service=PhotoPromos(client,100,seen,lambda *x:None,{})
  with self.assertRaises(RuntimeError):await service.publish(['MD-AAAA-BBBB-CCCC'],5,'source','Source')
  self.assertEqual(seen,set())
 async def test_success_marks_seen_and_routes_magicdrop(self):
  from bot import classify,is_scanner_post
  seen=set();client=SimpleNamespace(send_message=AsyncMock())
  saved=[];service=PhotoPromos(client,100,seen,lambda *x:saved.append(x),{})
  await service.publish(['MD-AAAA-BBBB-CCCC'],5,'source','Source')
  text=client.send_message.call_args.args[1]
  self.assertTrue(is_scanner_post(text));self.assertEqual(classify(text),{'magicdrop'})
  self.assertEqual(seen,{'MD-AAAA-BBBB-CCCC'});self.assertEqual(len(saved),1)
  await service.publish(['MD-AAAA-BBBB-CCCC'],5,'source','Source')
  self.assertEqual(client.send_message.await_count,1)

 async def test_only_allowlisted_channels_enter_ocr_queue(self):
  service=PhotoPromos(None,0,set(),lambda *x:None,{})
  m=SimpleNamespace(id=1,photo=SimpleNamespace(id=7),rich_message=None)
  self.assertFalse(service.enqueue(m,100,'another_channel','bandurka34'))
  self.assertFalse(service.enqueue(m,100,None,'magicproverka'))
  self.assertEqual(service.queue.qsize(),0)
  self.assertTrue(service.enqueue(m,101,'MagicProverka','Source'))
  self.assertTrue(service.enqueue(m,102,'bandurka34','Source'))
  self.assertTrue(service.enqueue(m,103,'Team1uke','Source'))
  self.assertEqual(service.queue.qsize(),3)

 async def test_restart_recovers_recent_allowed_sources_only(self):
  import time
  from datetime import datetime, timezone
  recent=SimpleNamespace(id=4,date=datetime.now(timezone.utc),photo=SimpleNamespace(id=14),rich_message=None)
  old=SimpleNamespace(id=2,date=datetime.fromtimestamp(time.time()-7201,timezone.utc),photo=SimpleNamespace(id=12),rich_message=None)
  client=SimpleNamespace(get_entity=AsyncMock(side_effect=lambda name:SimpleNamespace(id=5,username=name,title=name)),get_messages=AsyncMock(return_value=[recent,old]))
  service=PhotoPromos(client,0,set(),lambda *x:None,{})
  await service.recover(lambda entity:entity.username=='magicproverka')
  self.assertEqual(service.queue.qsize(),1)
  self.assertEqual((await service.queue.get())[0][1],4)
  client.get_messages.assert_awaited_once()
