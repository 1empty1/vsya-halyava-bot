import unittest
from unittest.mock import Mock, patch

from panel_draws import LiveDraws
from referral_poller import Target


class DrawTests(unittest.TestCase):
    def setUp(self):
        self.live = LiveDraws()
        self.controls = Mock()
        self.controls.paused.return_value = False
        self.controls.interval.return_value = 180

    def feed(self, site='caser', kind='profile', **changes):
        item = dict(status='active', code='TEST12', skin=dict(name='Knife', price=100),
                    prize=dict(count=2), participants=0, type='tickets')
        item.update(changes)
        self.live.observe((Target(site, kind, 'test', ''), [('alex', item)], True, None))

    def rows(self):
        return self.live.snapshot(self.controls)['rows']

    def test_duplicate_and_wheel(self):
        self.live.begin('caser')
        self.feed()
        self.feed(kind='raffle')
        self.feed(kind='wheel', code='WHEEL1')
        self.live.finish('caser')
        a, b = self.rows()
        self.assertEqual(a['url'], 'https://raffles.caser.new/alex/r/TEST12')
        self.assertEqual((a['price'], a['people']), (200, 0))
        self.assertEqual((b['url'], b['kind']), ('https://raffles.caser.new/alex', 'wheel'))
        self.live.begin('caser')
        self.live.finish('caser')
        self.assertFalse(self.rows())

    def test_inactive_and_invalid(self):
        for opts in (dict(paused=True), dict(status='finished'), dict(closing=True),
                     dict(ends_at='2020-01-01T00:00:00Z'), dict(code='../bad')):
            self.feed(**opts)
            self.assertFalse(self.rows())

    def test_upgrader_partial_cycle(self):
        self.live.begin('upgrader')
        self.feed('upgrader', skin=None, full='AK', price=23, image='//bad', open_ended=True)
        self.live.observe((Target('upgrader', 'profile', 'other', ''), [], False, TimeoutError()))
        row, = self.rows()
        self.assertEqual(row['url'], 'https://raffles.upgrader.vip/r/TEST12')
        self.assertEqual((row['image'], row['title'], row['hidden']), ('', 'AK', True))
        self.assertEqual(self.live.meta['upgrader']['failed'], 1)
        self.feed('upgrader', status='finished')
        self.assertFalse(self.rows())

    def test_paused_and_old_results(self):
        with patch('panel_draws.time.time', return_value=100):
            self.feed()
            self.live.finish('caser')
            self.controls.paused.return_value = True
            self.assertFalse(self.rows())
        self.controls.paused.return_value = False
        self.assertFalse(self.rows())
        self.assertTrue(self.live.snapshot(self.controls)['sites']['caser']['stale'])
