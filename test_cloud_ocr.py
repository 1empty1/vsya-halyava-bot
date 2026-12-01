import unittest
from cloud_ocr import parse
from promo_ocr import PhotoPromos
from types import SimpleNamespace
from unittest.mock import AsyncMock

class CloudTests(unittest.IsolatedAsyncioTestCase):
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
