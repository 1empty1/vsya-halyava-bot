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
        for site in ('MagicDrop','DogDrop','100Skins','Upgrader','Caser','BetBoom'):
            raw = raffle(site,url,'TWITCH','magicdrop')
            body, entities = parse(raw) if site == 'BetBoom' else parse_queue(raw)
            self.assertTrue(is_scanner_post(body))
            self.assertEqual(classify(body), {site.lower()})
            self.assertIn(url,[e.url for e in entities if isinstance(e,MessageEntityTextUrl)])
        self.assertEqual(parse_queue('old'), ('old',[]))

    def test_terms(self):
        import feed
        text = 'Cache за 169р\n(депозит 850р за 2 дня)\nMD-7ALQ-WA4C-****\nНео Кейс за 279р\n(депозит 1400р за 2 дня)\nMD-WJ3F-RAZP-****'
        self.assertEqual([feed.code_terms(text,c) for c in MD.findall(text)],['850 ₽ за 2 дня','1 400 ₽ за 2 дня'])
        for line, name, terms in [('MAGICDROP: КЕЙС "ИЗИ НОЖ" (30$ за 2 дня)\nПРОМОКОД - MD-AAAA-BBBB-CCCC','ИЗИ НОЖ','30 $ за 2 дня'),
                                  ('Мем на "PGL Major Singapore" - MD-AAAA-BBBB-**** (15 активаций / 500₽ депа)','PGL Major Singapore','500 ₽ · 15 активаций')]:
            code=MD.search(line)[0]
            self.assertEqual(magic_case(line,code,{})[0],name)
            self.assertEqual(feed.code_terms(line,code),terms)
        self.assertEqual(feed.conditions('+25 к депозиту, кейс за 169р'),('',''))
        self.assertEqual(feed.conditions('25 активаций сумма депозита за 2 дня 2500 рублей'),('2 500 ₽ за 2 дня','25 активаций'))
        self.assertEqual(feed.caption_terms('2) Кейс Ядерный (деп от 490 рублей за 2 дня, 20 активаций)','Ядерный'),'490 ₽ за 2 дня · 20 активаций')

    def test_solutions_and_vk(self):
        for site in ('Jabka','MagicDrop'):
            for platform in ('TELEGRAM','VK'):
                text,entities = parse(magic_post(platform,'A < B','https://t.me/example/1',[promo_block('ABC123','A & B')],site=site,solved=platform=='TELEGRAM'))
                self.assertIn('A < B', text)
                self.assertTrue(is_scanner_post(text))
                self.assertEqual(classify(text),{site.lower()})
                self.assertTrue(any(isinstance(e, MessageEntityCode) for e in entities))

    def test_jefree_deposit_is_not_the_case(self):
        from feed import code_terms, title
        url = 'https://magic-drop.win/case/team_spirit_dota'
        deposit = 'Минимальная сумма депозита за 2 дня 500 рублей'
        code = 'MD-MUW*-SIAP-JQFA'
        source = f'{url}\n{deposit}\n{code} - Team Spirit DOTA\n* - цифра от 0-9'
        self.assertIsNone(title(deposit))
        for labels in ({}, {url: deposit}, {url: url}):
            self.assertEqual(magic_case(source, code, labels), ('Team Spirit DOTA', url))
        self.assertEqual(code_terms(source, code), '500 ₽ за 2 дня')

    def test_links_without_labels_keep_their_own_codes(self):
        a, b = 'MD-J763-6N1L-72F4', 'MD-BBBB-CCCC-DDDD'
        url = 'https://magic-drop.win/case/'
        text = f'{a} {url}bloody\n{b} {url}new_case'
        self.assertEqual(magic_case(text, a, {}), ('Кровавый Кейс', url+'bloody'))
        self.assertEqual(magic_case(text, b, {}), ('New case', url+'new_case'))
        self.assertIn('href=', promo_block(b, None, url+'new_case'))
