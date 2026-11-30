import unittest
import numpy as np
from promo_ocr import refine_ones

class GlyphTests(unittest.TestCase):
 def banner(self, forms):
  image=np.zeros((52,14*30+10,3),dtype=np.uint8)
  for i,form in enumerate(forms):
   x=10+i*30
   if form=='I':image[8:42,x+8:x+16]=255
   elif form=='1':
    image[8:42,x+8:x+16]=255
    image[12:19,x+2:x+8]=255
   else:
    image[8:42,x+2:x+22]=255
    image[14:36,x+7:x+17]=0
  return image
 def test_corrects_straight_bar_without_changing_true_ones(self):
  code='MD-J89O-0K0H-111M'
  forms=list('MDJ89O0K0H1I1M')
  self.assertEqual(refine_ones(self.banner(forms),code),'MD-J89O-0K0H-1I1M')
 def test_no_correction_when_segmentation_incomplete(self):
  image=self.banner(list('MDJ89O0K0H1I1M'))
  image[:,0:45]=0
  self.assertEqual(refine_ones(image,'MD-J89O-0K0H-111M'),'MD-J89O-0K0H-111M')
 def test_does_not_replace_all_ones(self):
  code='MD-LOX8-T1TH-XRQ1'
  self.assertEqual(refine_ones(self.banner(list(code.replace('-',''))),code),code)
