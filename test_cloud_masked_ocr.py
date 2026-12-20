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

 def test_only_barrels_in_reading_order(self):
  import cv2
  import numpy as np
  from cloud_ocr import barrel_sheet
  image=np.full((660,768,3),245,np.uint8)
  for row,positions in enumerate(((0,2,5,7),(1,3,4,6),(0,3,5,6))):
   y=80+row*200
   for col in range(8):
    x=68+col*90
    if col in positions:
     cv2.ellipse(image,(x,y),(32,52),0,0,360,(10,140,230),-1)
     shade=20+15*(row*4+positions.index(col))
     cv2.circle(image,(x,y),14,(shade,)*3,-1)
    else:
     cv2.rectangle(image,(x-40,y-37),(x+40,y+38),(10,140,230),-1)
  photo=cv2.imencode('.jpg',image)[1]
  sheet=barrel_sheet(photo,[4]*3)
  self.assertIsNotNone(sheet)
  grid=cv2.imdecode(np.frombuffer(sheet,np.uint8),0)
  np.testing.assert_allclose(grid[72::144,72::144].flatten(),20+15*np.arange(12),atol=6)
  self.assertIsNone(barrel_sheet(photo,[4]*2))
  self.assertIsNone(barrel_sheet(cv2.imencode('.jpg',image*0)[1],[4]*3))

if __name__=='__main__':unittest.main()
