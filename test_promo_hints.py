import unittest
from promo_hints import resolve_masked_promo

class PromoHintTests(unittest.TestCase):
 def test_russian_digit_hint_in_same_line(self):
  text='ПРОМО НА MD-*BPP-LSIX-JUOX (вместо * цифра три) (от 1320р)'
  self.assertEqual(resolve_masked_promo(text,'MD-*BPP-LSIX-JUOX'),'MD-3BPP-LSIX-JUOX')

 def test_explicit_digit_assignment(self):
  self.assertEqual(resolve_masked_promo('Код MD-*BPP-LSIX-JUOX | * = 3','MD-*BPP-LSIX-JUOX'),'MD-3BPP-LSIX-JUOX')

 def test_conflicting_or_unrelated_hints_do_not_guess(self):
  code='MD-*BPP-LSIX-JUOX'
  self.assertEqual(resolve_masked_promo('MD-*BPP-LSIX-JUOX (вместо * цифра три или четыре)',code),code)
  self.assertEqual(resolve_masked_promo('MD-*BPP-LSIX-JUOX\nдругой код: * = 3',code),code)

 def test_replaces_repeated_placeholder_consistently(self):
  code='MD-**PP-LSIX-JUOX'
  self.assertEqual(resolve_masked_promo('MD-**PP-LSIX-JUOX (вместо * цифра три)',code),'MD-33PP-LSIX-JUOX')

if __name__=='__main__':unittest.main()
