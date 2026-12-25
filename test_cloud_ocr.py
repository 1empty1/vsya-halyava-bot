import json
import unittest
from cloud_ocr import parse
from promo_ocr import PhotoPromos
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


class CloudRequestTests(unittest.TestCase):
 def test_no_candidate_rows_use_one_whole_image_cloud_scan(self):
  from cloud_ocr import recognize
  session_context=MagicMock();session=session_context.__aenter__.return_value
  context=MagicMock();response=MagicMock();context.__aenter__.return_value=response
  response.json=AsyncMock(return_value={'choices':[{'message':{'content':'[]'}}]})
  session.post=MagicMock(return_value=context)
  timings={}
  with patch('cloud_ocr.prepare',return_value=(b'',b'whole-image',0)),patch('aiohttp.ClientSession',return_value=session_context):
   items=recognize('unused.jpg','test-key',[],timings)
  self.assertEqual(items,[])
  self.assertEqual(session.post.call_count,1)
  self.assertIn('full_image',timings)
  content=session.post.call_args.kwargs['json']['messages'][0]['content']
  self.assertEqual(content[1]['image_url']['url'],'data:image/jpeg;base64,d2hvbGUtaW1hZ2U=')

 def test_empty_crop_scan_falls_back_to_full_image_for_codes(self):
  from cloud_ocr import recognize
  session_context=MagicMock();session=session_context.__aenter__.return_value
  contexts=[]
  for values in [['',''],['MD-AAAA-BBBB-CCCC','MD-ABCD-EFGH-IJKL']]:
   context=MagicMock();response=MagicMock();context.__aenter__.return_value=response
   response.json=AsyncMock(return_value={'choices':[{'message':{'content':json.dumps(values)}}]})
   contexts.append(context)
  session.post=MagicMock(side_effect=contexts)
  timings={}
  with patch('cloud_ocr.prepare',return_value=(b'crops',b'original',2)),patch('aiohttp.ClientSession',return_value=session_context):
   items=recognize('unused.jpg','test-key',['Cache','Admin'],timings)
  self.assertEqual([item['code'] for item in items],['MD-AAAA-BBBB-CCCC','MD-ABCD-EFGH-IJKL'])
  self.assertEqual([item['case'] for item in items],['Cache','Admin'])
  self.assertEqual(session.post.call_count,2)
  self.assertIn('full_image',timings)

 def test_invalid_cloud_row_gets_one_cloud_retry(self):
  from cloud_ocr import recognize
  session_context=MagicMock();session=session_context.__aenter__.return_value
  contexts=[]
  for values in [['MD-BAD','MD-ABCD-EFGH-IJKL'],['MD-AAAA-BBBB-CCCC','MD-ABCD-EFGH-IJKL']]:
   context=MagicMock();response=MagicMock();context.__aenter__.return_value=response
   response.json=AsyncMock(return_value={'choices':[{'message':{'content':json.dumps(values)}}]})
   contexts.append(context)
  session.post=MagicMock(side_effect=contexts)
  timings={}
  with patch('cloud_ocr.prepare',return_value=(b'crops',b'original',2)),patch('aiohttp.ClientSession',return_value=session_context):
   items=recognize('unused.jpg','test-key',['Cache','Админ'],timings)
  self.assertEqual([item['code'] for item in items],['MD-AAAA-BBBB-CCCC','MD-ABCD-EFGH-IJKL'])
  self.assertEqual(session.post.call_count,2)
  self.assertIn('full_image',timings)
  for call in session.post.call_args_list:
   self.assertLessEqual(call.kwargs['json']['max_completion_tokens'],512)

 def test_caption_names_skip_request_only_if_recognized_count_matches(self):
  from cloud_ocr import recognize
  codes = ['MD-ABCD-EFGH-IJKL', 'MD-MNOP-QRST-UVWX']
  for names, expected_names, requests in [
   (['Bandurka', 'Админ'], ['Bandurka', 'Админ'], 1),
   (['Bandurka'], ['API case one', 'API case two'], 2),
  ]:
   with self.subTest(names=names):
    session_context = MagicMock()
    session = session_context.__aenter__.return_value
    responses = [codes, ['API case one', 'API case two']]
    contexts = []
    for values in responses:
     request_context = MagicMock()
     response = MagicMock()
     request_context.__aenter__.return_value = response
     response.json = AsyncMock(
      return_value={'choices': [{'message': {'content': json.dumps(values)}}]})
     contexts.append(request_context)
    session.post = MagicMock(side_effect=contexts)
    timings = {}
    with patch('cloud_ocr.prepare', return_value=(b'crops', b'original', 2)), patch(
     'aiohttp.ClientSession', return_value=session_context):
     items = recognize('unused.jpg', 'test-key', names, timings)
    self.assertEqual(session.post.call_count, requests)
    self.assertEqual([item['code'] for item in items], codes)
    self.assertEqual([item['case'] for item in items], expected_names)
    self.assertEqual('cases' in timings, requests == 2)

class CloudRecoveryTests(unittest.TestCase):
    codes = ['MD-XZWJ-SIKW-4WSX', 'MD-4ENK-7VLG-62J8', 'MD-MJ4F-H17K-74R7']
    names = ['Bandurka', 'Паучий', 'Императорский']

    def scan(self, *responses):
        from cloud_ocr import recognize
        contexts = []
        for rows in responses:
            if isinstance(rows, Exception):
                contexts.append(rows)
                continue
            context = MagicMock()
            context.__aenter__.return_value = MagicMock()
            context.__aenter__.return_value.json = AsyncMock(
                return_value={'choices': [{'message': {'content': json.dumps(rows)}}]})
            contexts.append(context)
        timings = {}
        with patch('cloud_ocr.prepare', return_value=(b'rows', b'original', 4)) as prepare, patch(
                'aiohttp.ClientSession') as client:
            post = client.return_value.__aenter__.return_value.post = MagicMock()
            post.side_effect = contexts
            result = recognize('10655.jpg', 'test', self.names, timings)
            prepare.assert_called_once()
            self.assertEqual(post.call_count, len(responses))
        return result, timings

    def test_bandurka_10655_three_valid_codes_with_extra_heading(self):
        for rows in [self.codes, ['', *self.codes]]:
            items, timings = self.scan(rows)
            self.assertEqual([i['case'] for i in items], self.names)
            self.assertEqual([i['code'] for i in items], self.codes)
            self.assertNotIn('full_image', timings)

    def test_missing_codes_or_timeout_recheck_whole_image_once(self):
        for rows in [TimeoutError(), self.codes[:2], ['', *self.codes[:2], '']]:
            items, timings = self.scan(rows, self.codes)
            self.assertIn('full_image', timings)
            self.assertEqual([i['code'] for i in items], self.codes)

    def test_retry_cannot_erase_valid_codes_or_assign_wrong_cases(self):
        items, _ = self.scan(['', *self.codes[:2], ''], TimeoutError())
        self.assertEqual(items, [{'code': code, 'case': ''} for code in self.codes[:2]])

    def test_advertised_but_empty_is_not_a_success(self):
        with self.assertRaisesRegex(ValueError, 'Missing advertised'):
            self.scan([''] * 4, [])

    def test_auth_failure_is_not_retried(self):
        import aiohttp
        with self.assertRaises(aiohttp.ClientResponseError):
            self.scan(aiohttp.ClientResponseError(None, (), status=401))


class CloudTests(unittest.IsolatedAsyncioTestCase):
 def test_merges_split_glyph_runs_for_one_code_line(self):
  from cloud_ocr import merge_code_fragments
  left=[(x,100,20,34,1000) for x in range(0,280,20)]
  first_part=[(x,100,20,34,1000) for x in range(400,500,20)]
  second_part=[(x,100,20,34,1000) for x in range(566,726,20)]
  merged=merge_code_fragments([left,first_part,second_part])
  self.assertEqual([len(part) for part in merged],[14,13])

 def test_keeps_two_complete_codes_in_same_image_row_separate(self):
  from cloud_ocr import merge_code_fragments
  left=[(x,100,20,34,1000) for x in range(0,280,20)]
  right=[(x,100,20,34,1000) for x in range(400,680,20)]
  self.assertEqual([len(part) for part in merge_code_fragments([left,right])],[14,14])

 def test_non_promo_crop_rows_are_explicitly_empty(self):
  from cloud_ocr import promo_rows
  self.assertEqual(promo_rows(['MD-ABCD-EFGH-IJKL','',''],3),['MD-ABCD-EFGH-IJKL'])
  self.assertEqual(promo_rows(['',''],2),[])
  self.assertEqual(promo_rows(['БЕСПЛАТНЫЙ КЕЙС','MD-ABCD-EFGH-IJKL'],2),['MD-ABCD-EFGH-IJKL'])
  self.assertEqual(promo_rows(['MD - ABCD - EFGH - IJKL'],1),['MD-ABCD-EFGH-IJKL'])
  for rows,count in [(['MD-INVALID',''],2),(['MD-ABCD-EFGH-IJKL'],2)]:
   with self.assertRaises(ValueError):promo_rows(rows,count)

 def test_full_image_parser_accepts_only_complete_unique_codes(self):
  from cloud_ocr import full_image_rows
  self.assertEqual(full_image_rows(['MD-ABCD-EFGH-IJKL','md - aaaa - bbbb - cccc','']),
                   ['MD-ABCD-EFGH-IJKL','MD-AAAA-BBBB-CCCC'])
  self.assertEqual(full_image_rows([]),[])
  self.assertEqual(full_image_rows(['МD-ABCD-ЕFGН-ІJKL']),['MD-ABCD-EFGH-IJKL'])
  with self.assertRaises(ValueError):full_image_rows(['MD-INVALID'])
 def test_reject_partial_and_malformed(self):
  for text in ['{"items":[]}', '{"items":[{"code":"MD-INVALID"}]}']:
   with self.assertRaises(ValueError):parse(text,1)
 def test_parse_fenced(self):
  self.assertEqual(parse('```json\n{"items":[{"code":"MD-ABCD-EFGH-IJKL","case":"Admin"}]}\n```',1)[0]['case'],'Admin')
 async def test_copyable_code_and_escaped_case(self):
  client=SimpleNamespace(send_message=AsyncMock());seen=set()
  p=PhotoPromos(client,1,seen,lambda *a:None,{})
  await p.publish([{'code':'MD-ABCD-EFGH-IJKL','case':'<Admin>'}],1,'magicproverka','<Source>')
  args=client.send_message.call_args
  self.assertEqual(args.kwargs['parse_mode'],'html')
  self.assertIn('<code>MD-ABCD-EFGH-IJKL</code>',args.args[1])
  self.assertIn('&lt;Admin&gt;',args.args[1])
  self.assertIn('MD-ABCD-EFGH-IJKL',seen)

 async def test_photo_caption_preserves_code_format(self):
  client=SimpleNamespace(send_file=AsyncMock(),send_message=AsyncMock())
  service=PhotoPromos(client,1,set(),lambda *a:None,{})
  photo=object()
  await service.publish([{'code':'MD-ABCD-EFGH-IJKL','case':'Админ'}],4,'magicproverka','Test',photos=[photo])
  client.send_message.assert_not_awaited()
  self.assertIs(client.send_file.call_args.args[1],photo)
  self.assertIn('📦 Админ\n🔑 <code>MD-ABCD-EFGH-IJKL</code>',client.send_file.call_args.kwargs['caption'])
  self.assertIn('<code>MD-ABCD-EFGH-IJKL</code>',client.send_file.call_args.kwargs['caption'])
 def test_caption_names_require_complete_numbering(self):
  from promo_ocr import caption_cases
  text='1) Кейс Bandurka (деп от 1800)\n2) Кейс Запрещенное (деп от 1400)'
  self.assertEqual(caption_cases(text,2),['Bandurka','Запрещенное'])
  self.assertEqual(caption_cases(text,3),[])
  self.assertEqual(caption_cases('2) Кейс Админ (деп)',1),[])

 async def test_photo_keeps_seen_case_when_other_codes_are_new(self):
  client=SimpleNamespace(send_file=AsyncMock(),send_message=AsyncMock())
  seen={'MD-AW8Z-NIDR-Z3EZ'}
  saved=[]
  service=PhotoPromos(client,1,seen,lambda *a:saved.append(a),{})
  items=[{'code':'MD-X8ES-P3S4-4LO3','case':'Bandurka'},{'code':'MD-AW8Z-NIDR-Z3EZ','case':'Запрещенное'}]
  await service.publish(items,3,'magicproverka','Test',photos=[object()])
  self.assertIn('MD-AW8Z-NIDR-Z3EZ',client.send_file.call_args.kwargs['caption'])
  self.assertIn('Запрещенное',client.send_file.call_args.kwargs['caption'])
  self.assertEqual(len(saved),1)
  await service.publish(items,4,'magicproverka','Test',photos=[object()])
  self.assertEqual(client.send_file.await_count,1)
