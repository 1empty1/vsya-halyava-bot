import unittest
from cloud_ocr import parse_masked_suffixes

class MaskedOCRTests(unittest.TestCase):
 def test_suffixes_complete_in_caption_order(self):
  codes=['MD-G72L-THYL-****','MD-HF4R-BLXU-****']
  cases=['Ядерный Кейс','Жаб Жабыч']
  values=['Z8DD','Z5PD']
  self.assertEqual(parse_masked_suffixes(codes,cases,values),[
   {'code':'MD-G72L-THYL-Z8DD','case':'Ядерный Кейс'},
   {'code':'MD-HF4R-BLXU-Z5PD','case':'Жаб Жабыч'}])

 def test_unclear_or_wrong_length_suffix_is_rejected(self):
  for values in (['Z8D'],['Z8DD','Z5P'],['Z8DD','']):
   with self.assertRaises(ValueError):parse_masked_suffixes(['MD-G72L-THYL-****']*len(values),['Case']*len(values),values)

if __name__=='__main__':unittest.main()
