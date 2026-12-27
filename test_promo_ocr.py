import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from promo_ocr import OCRWorker, photo_post_key


def fake_worker(*responses, ready=False):
    process = MagicMock(returncode=None)
    process.stdin.drain = AsyncMock()
    startup = [b'{"worker_ready":true}\n'] if ready else []
    process.stdout.readline = AsyncMock(side_effect=[*startup, *responses])
    process.wait = AsyncMock()
    return process


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def test_cloud_no_candidate_rows_do_not_start_slow_local_fallback(self):
        import os
        from promo_ocr import process_image
        def recognize(*args):
            args[-1]['full_image'] = 0.4
            return []
        with patch.dict(os.environ, GROQ_API_KEY='test-key'), patch(
                'cloud_ocr.recognize', side_effect=recognize) as cloud:
            result = process_image('unused.jpg', [], [])
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['backend'], 'groq-full-image')
        cloud.assert_called_once()

    async def test_start_waits_for_worker_initialization(self):
        worker = OCRWorker()
        process = fake_worker(ready=True)
        with patch('asyncio.create_subprocess_exec', new=AsyncMock(return_value=process)):
            await worker.start()
        process.stdout.readline.assert_awaited_once()
        self.assertIs(worker.process, process)
        await worker.close()

    def test_cloud_failure_does_not_start_local_fallback(self):
        import os
        from promo_ocr import process_image
        with patch.dict(os.environ, GROQ_API_KEY='test-key'), patch(
                'cloud_ocr.prepare', return_value=(b'crop', b'image', 1)), patch(
                'aiohttp.ClientSession') as client:
            cloud = client.return_value.__aenter__.return_value.post = MagicMock()
            cloud.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                process_image('unused.jpg', [], [])
        self.assertEqual(cloud.call_count, 2)

    async def test_worker_has_bounded_cloud_deadline(self):
        worker = OCRWorker()
        process = fake_worker(b'{"backend":"groq-crops","codes":[]}')
        worker.process = process
        start = asyncio.get_running_loop().time()
        with patch('promo_ocr.asyncio.timeout_at', wraps=asyncio.timeout_at) as deadline:
            await worker.request('bounded.jpg')
        self.assertAlmostEqual(deadline.call_args.args[0] - start, 8, delta=0.1)

    async def test_crash_retry_reuse_cloud_only(self):
        crashed = fake_worker(b'', ready=True)
        warm = fake_worker(b'{"backend":"groq-crops","peak_rss_mb":216,"rss_mb":85,"codes":[]}',
                           b'{"backend":"groq-crops","codes":[]}', ready=True)
        replacement = fake_worker(ready=True)
        worker = OCRWorker()
        with patch('asyncio.create_subprocess_exec', side_effect=[crashed, warm, replacement]) as spawn:
            await worker.request('one.jpg')
            self.assertIs(worker.process, warm)
            crashed.wait.assert_awaited_once()
            await worker.request('two.jpg')
            self.assertEqual(warm.stdin.write.call_count, 2)
            warm.wait.assert_not_awaited()
            self.assertIs(worker.process, warm)
            await worker.close()
            self.assertEqual(spawn.await_count, 2)
            self.assertIsNone(worker.process)

    async def test_local_fallback_backend_is_rejected(self):
        worker = OCRWorker()
        process = fake_worker(b'{"backend":"local-fallback","codes":[]}')
        worker.process = process
        with self.assertRaisesRegex(RuntimeError, 'unexpected backend'):
            await worker.request('fallback.jpg')
        process.wait.assert_awaited_once()
        self.assertIsNone(worker.process)

    async def test_cancel_discards_partial_reply(self):
        worker = OCRWorker()
        process = fake_worker(asyncio.CancelledError())
        worker.process = process
        with self.assertRaises(asyncio.CancelledError):
            await worker.request('cancelled.jpg')
        process.wait.assert_awaited_once()
        self.assertIsNone(worker.process)
from promo_ocr import extract_codes, photos_for_message, PhotoPromos, caption_cases, case_links_from_labels, text_link_labels, masked_codes_from_caption, linked_case_names, OCR_CHANNELS

class OCRTests(unittest.IsolatedAsyncioTestCase):
 def test_case_links_are_matched_by_embedded_label(self):
  caption='1) Кейс Bandurka (деп от 1800)\n2) Кейс Запрещенное (деп от 1400)'
  names=caption_cases(caption,2)
  links={'https://magic-drop.win/case/bandurka':'Bandurka','https://magic-drop.win/case/restricted':'Запрещенное'}
  self.assertEqual(names,['Bandurka','Запрещенное'])
  self.assertEqual(case_links_from_labels(names,links),['https://magic-drop.win/case/bandurka','https://magic-drop.win/case/restricted'])

 def test_case_links_reject_non_case_and_unmatched_urls(self):
  self.assertEqual(case_links_from_labels(['Bandurka'],{'https://evil.test/case/bandurka':'Bandurka'}),[''])
  self.assertEqual(case_links_from_labels(['Other'],{'https://magic-drop.win/case/bandurka':'Bandurka'}),[''])

 def test_telegram_text_link_labels_handle_utf16_offsets(self):
  from telethon.tl.types import MessageEntityTextUrl
  text='✈️ Кейс Bandurka'
  # Telethon offsets use UTF-16 units: the leading plane emoji occupies two.
  message=SimpleNamespace(message=text,entities=[MessageEntityTextUrl(offset=8,length=8,url='https://magic-drop.win/case/bandurka')])
  self.assertEqual(text_link_labels(message),{'https://magic-drop.win/case/bandurka':'Bandurka'})

 def test_masked_suffix_codes_and_linked_case_names(self):
  caption='Ядерный Кейс за 79р - MD-G72L-THYL-****\nЖаб Жабыч за 229р - MD-HF4R-BLXU-****'
  links={'https://magic-drop.win/case/nuclear':'Ядерный Кейс','https://magic-drop.win/case/team_spirit_zhab':'Жаб Жабыч'}
  self.assertEqual(masked_codes_from_caption(caption),['MD-G72L-THYL-****','MD-HF4R-BLXU-****'])
  self.assertEqual(linked_case_names(caption,links,2),['Ядерный Кейс','Жаб Жабыч'])
  self.assertIn('plusvibeee',OCR_CHANNELS)

 def test_strict_codes_and_no_guessed_characters(self):
  rows=[([], 'MD-BUYS-DRQ8-JCEI', .98),([], 'MD-WM22-I3SU-IZDY', .97),([], 'MD-LOX8-T1TH-XRQ1', .99),([], 'MD-J89O-0K0H-1I1M', .95),([], 'MD-AAAA-BBBB-CCCC', .2),([], 'MD-AAAA-BBBB-CCCCD', .99)]
  self.assertEqual([x['code'] for x in extract_codes(rows)],['MD-BUYS-DRQ8-JCEI','MD-WM22-I3SU-IZDY','MD-LOX8-T1TH-XRQ1','MD-J89O-0K0H-1I1M'])
 def test_normalize_spacing_only(self):
  self.assertEqual(extract_codes([([], 'MD – ABCD - EFGH - IJKL', .99)])[0]['code'],'MD-ABCD-EFGH-IJKL')
  self.assertEqual(extract_codes([([], 'МD-ABCD-ЕFGН-ІJKL', .99)])[0]['code'],'MD-ABCD-EFGH-IJKL')
 def test_rich_photos(self):
  p=SimpleNamespace(id=7)
  m=SimpleNamespace(photo=None,rich_message=SimpleNamespace(photos=[p]))
  self.assertEqual(photos_for_message(m),[p])
 async def test_queue_only_target_photo_and_dedup(self):
  service=PhotoPromos(None,0,set(),lambda *x:None,{})
  p=SimpleNamespace(id=7);m=SimpleNamespace(id=1,photo=p,rich_message=None)
  self.assertTrue(service.enqueue(m,100,'bandurka34','Source',{'https://magic-drop.win/case/a':'A'}))
  self.assertFalse(service.enqueue(m,100,'bandurka34','Source'))
  self.assertEqual(service.queue.qsize(),1)

 async def test_persisted_photo_post_is_not_scanned_again_after_restart(self):
  message=SimpleNamespace(id=1,photo=SimpleNamespace(id=7),rich_message=None,raw_text='caption')
  key=photo_post_key(message,'magicproverka')
  service=PhotoPromos(None,0,set(),lambda *x:None,{},seen_posts={key})
  self.assertFalse(service.enqueue(message,100,'magicproverka','Source',recovery=True))
  self.assertEqual(service.queue.qsize(),0)

 def test_photo_post_key_changes_when_caption_is_edited(self):
  photo=SimpleNamespace(id=9)
  first=SimpleNamespace(id=2,photo=photo,rich_message=None,raw_text='promo soon')
  edited=SimpleNamespace(id=2,photo=photo,rich_message=None,raw_text='promo code MD-AAAA-BBBB-****')
  self.assertNotEqual(photo_post_key(first,'bandurka34'),photo_post_key(edited,'bandurka34'))

 async def test_successful_empty_scan_is_persisted(self):
  seen_posts=set();saved=[]
  service=PhotoPromos(None,0,set(),lambda *x:None,{},seen_posts=seen_posts,save_post=saved.append)
  service.read_post=AsyncMock(return_value=[])
  service.publish=AsyncMock()
  message=SimpleNamespace(id=4,photo=SimpleNamespace(id=14),rich_message=None)
  self.assertTrue(service.enqueue(message,100,'magicproverka','Source',recovery=True))
  task=asyncio.create_task(service.process_queue())
  try:
   await asyncio.wait_for(service.queue.join(),2)
   key=photo_post_key(message,'magicproverka')
   self.assertEqual(saved,[key])
   self.assertIn(key,seen_posts)
  finally:
   task.cancel()
   with self.assertRaises(asyncio.CancelledError):await task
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
  from telethon.extensions.html import parse
  text=parse(text)[0]
  self.assertTrue(is_scanner_post(text));self.assertEqual(classify(text),{'magicdrop'})
  self.assertEqual(seen,{'MD-AAAA-BBBB-CCCC'});self.assertEqual(len(saved),1)
  await service.publish(['MD-AAAA-BBBB-CCCC'],5,'source','Source')
  self.assertEqual(client.send_message.await_count,1)

 async def test_publish_links_case_name_above_code(self):
  client=SimpleNamespace(send_message=AsyncMock())
  service=PhotoPromos(client,100,set(),lambda *x:None,{})
  await service.publish([{'code':'MD-AAAA-BBBB-CCCC','case':'Bandurka','case_url':'https://magic-drop.win/case/bandurka'}],5,'source','Source')
  text=client.send_message.call_args.kwargs['parse_mode']
  body=client.send_message.call_args.args[1]
  self.assertEqual(text,'html')
  self.assertIn('📦 <a href="https://magic-drop.win/case/bandurka">Bandurka</a>\n🔑 <code>MD-AAAA-BBBB-CCCC</code>',body)
  self.assertNotIn('📦 Bandurka',body)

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

 async def test_only_hinted_puzzle_variant_is_copyable(self):
  from promo_ocr import puzzle_hint
  from telethon.extensions.html import parse
  from telethon.tl.types import MessageEntityCode
  self.assertIsNone(puzzle_hint('Буквы на сундуках или бочках'))
  self.assertIsNone(puzzle_hint('Символы на фото'))
  for hint,first in [('ПРАВИЛЬНЫЕ СИМВОЛЫ НА СУНДУКАХ,','LCPC'),('Буквы в бочках','TAXM'),('', None),('Символы в сундуках или бочках', None)]:
   client=SimpleNamespace(send_file=AsyncMock())
   saved=[]
   service=PhotoPromos(client,100,set(),lambda *x:saved.append(x[0]),{})
   service.recognize=AsyncMock(return_value=[dict(case='Cache',chests='MD-2787-5M26-LCPC',barrels='MD-2787-5M26-TAXM')])
   caption='Cache MD-2787-5M26-**** '+hint
   codes=await service.read_post([1],caption,{},(5,4))
   await service.publish(codes,4,'magicproverka','Test',photos=[1],caption=caption)
   text,entities=parse(client.send_file.await_args.kwargs['caption'])
   expected=['MD-2787-5M26-'+first] if first else []
   self.assertEqual(sum(isinstance(e,MessageEntityCode) for e in entities),len(expected))
   self.assertEqual(text.count('по подсказке'),len(expected))
   self.assertEqual(text.count('MD-2787-5M26-'),len(expected))
   self.assertEqual(service.seen,set(expected))
   self.assertEqual(saved,expected)
   if first:
    self.assertIn(expected[0],text)
    self.assertNotIn('Бочки' if first=='LCPC' else 'Сундуки',text)
   else:
    self.assertIn('Подсказка неясна',text)

 async def test_three_cases_have_one_code_each(self):
  client=SimpleNamespace(send_file=AsyncMock())
  service=PhotoPromos(client,100,set(),lambda *x:None,{})
  service.recognize=AsyncMock(return_value=[
   dict(case=name,chests=prefix+right,barrels=prefix+wrong,code=prefix+wrong)
   for name,prefix,right,wrong in [('Ядерный','MD-53VV-PWFC-','FNS8','TAXM'),
    ('Аниме','MD-88YJ-JQG0-','105Y','RKQF'),('Cobblestone','MD-3VXV-HK16-','9A8Q','EVHT')]])
  caption='Правильные символы в сундуках'
  codes=await service.read_post([1],caption,{},(5,4))
  await service.publish(codes,4,'plusvibeee','Test',photos=[1],caption=caption)
  body=client.send_file.await_args.kwargs['caption']
  self.assertEqual(body.count('<code>'),3)
  self.assertNotIn('Бочки',body)
  for code in ['MD-53VV-PWFC-FNS8','MD-88YJ-JQG0-105Y','MD-3VXV-HK16-9A8Q']:
   self.assertIn('<code>'+code+'</code>',body)
  self.assertEqual(service.status['ocr_codes_sent'],3)

 async def test_live_masked_post_preempts_recovery_and_resumes(self):
  service=PhotoPromos(None,0,set(),lambda *x:None,{})
  entered=asyncio.Event()
  calls=[]
  async def recognize(photo,*args,**kwargs):
   calls.append(photo.id)
   if len(calls)==1:
    entered.set()
    await asyncio.Event().wait()
   if photo.id==2:
    self.assertEqual(args,(['MD-AAAA-BBBB-****'],['']))
   return []
  service.recognize=recognize
  service.publish=AsyncMock()
  def enqueue(n,background):
   msg=SimpleNamespace(id=n,photo=SimpleNamespace(id=n),raw_text='MD-AAAA-BBBB-****' if n==2 else '')
   return service.enqueue(msg,5,'magicproverka','Source',{},recovery=background)
  enqueue(1,True)
  task=asyncio.create_task(service.process_queue())
  try:
   await asyncio.wait_for(entered.wait(),2)
   enqueue(3,False)
   enqueue(2,False)
   await asyncio.wait_for(service.queue.join(),2)
   self.assertEqual(calls,[1,2,3,1])
   self.assertEqual(service.publish.await_count,3)
   self.assertTrue(service.status['ocr_live_seen'])
  finally:
   task.cancel()
   with self.assertRaises(asyncio.CancelledError):await task

 async def test_restart_recovers_recent_allowed_sources_only(self):
  import time
  from datetime import datetime, timezone
  recent=SimpleNamespace(id=4,date=datetime.now(timezone.utc),photo=SimpleNamespace(id=14),rich_message=None)
  old=SimpleNamespace(id=2,date=datetime.fromtimestamp(time.time()-7201,timezone.utc),photo=SimpleNamespace(id=12),rich_message=None)
  client=SimpleNamespace(get_entity=AsyncMock(side_effect=lambda name:SimpleNamespace(id=5,username=name,title=name)),get_messages=AsyncMock(return_value=[recent,old]))
  service=PhotoPromos(client,0,set(),lambda *x:None,{})
  await service.recover(lambda entity:entity.username=='magicproverka')
  self.assertEqual(service.queue.qsize(),1)
  self.assertEqual((await service.queue.get())[2][0][1],4)
  client.get_messages.assert_awaited_once()
