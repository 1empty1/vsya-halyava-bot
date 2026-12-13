import unittest
from telethon.extensions.html import parse
from telethon.tl.types import MessageEntityCode, MessageEntityTextUrl
from bot import classify, is_scanner_post
from feed import MD, magic_case, magic_post, promo_block, hint, raffle, parse_queue


class FeedTests(unittest.TestCase):
    def test_wokomilka(self):
        text = """Cache за 169р на MAGIC DROP
(депозит 850р за 2 дня)

MD-7ALQ-WA4C-****

Нео Кейс за 279р на MAGIC DROP
(депозит 1400р за 2 дня)

MD-WJ3F-RAZP-****

❗ Вторая часть будет на стриме для всех"""
        blocks = [promo_block(c, *magic_case(text,c,{})) for c in MD.findall(text)]
        self.assertEqual(blocks, ['📦 Cache\n🔑 <code>MD-7ALQ-WA4C-****</code>',
                                  '📦 Нео\n🔑 <code>MD-WJ3F-RAZP-****</code>'])
        self.assertEqual(hint(text), 'Подсказка на стриме')
        body, entities = parse(magic_post('TELEGRAM','A & B','https://t.me/wokomilkaa/1',blocks,hint(text)))
        self.assertTrue(is_scanner_post(body))
        self.assertEqual(classify(body), {'magicdrop'})
        self.assertEqual(sum(isinstance(e,MessageEntityCode) for e in entities), 2)

    def test_delight(self):
        text = """Magic-Drop – https://magic-drop.win/utm/delight
MD-6P43-NON5-CD03 – Паучий Кейс – 25 активаций сумма депозита за 2 дня 2500 рублей
MD-QQW8-9NBW-FR4E – Пустынный Кейс – 25 активаций сумма депозита за 2 дня 1100 рублей
MD-Z5X6-1O7G-8FAI – Ядерный Кейс – 25 активаций сумма депозита за 2 дня 400 рублей"""
        self.assertEqual([magic_case(text,c,{})[0] for c in MD.findall(text)], ['Паучий','Пустынный','Ядерный'])

    def test_link_not_inherited(self):
        url = 'https://magic-drop.win/case/nuclear'
        text = f'Ядерный ({url}) за 79р\nMD-AAAA-BBBB-CCCC\nMD-DDDD-EEEE-FFFF'
        self.assertEqual(magic_case(text, 'MD-AAAA-BBBB-CCCC', {url:'Ядерный'}), ('Ядерный',url))
        self.assertEqual(magic_case(text, 'MD-DDDD-EEEE-FFFF', {}), (None,None))
        self.assertEqual(hint(text), 'Часть кода скрыта')

    def test_raffle_links_and_routing(self):
        url = 'https://dogdrop.io/?g=abcd'
        for site in ('MagicDrop','DogDrop','Upgrader','Caser','BetBoom'):
            raw = raffle(site,url,'TWITCH','magicdrop')
            body, entities = parse(raw) if site == 'BetBoom' else parse_queue(raw)
            self.assertTrue(is_scanner_post(body))
            self.assertEqual(classify(body), {site.lower()})
            self.assertIn(url,[e.url for e in entities if isinstance(e,MessageEntityTextUrl)])
        self.assertEqual(parse_queue('old'), ('old',[]))
