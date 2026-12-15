import json
import sqlite3
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from telethon.extensions.html import parse

import bot
import youtube_monitor as yt

VIDEO = 'Ev2I00UE6yw'
UP = 'https://raffles.upgrader.vip/r/F5GJEA'
CA = 'https://raffles.caser.gg/wise/r/9VDUMK'


def xml(text, short=False, age=60):
    ts = datetime.fromtimestamp(time.time()-age, timezone.utc).isoformat()
    path = 'shorts/' if short else 'watch?v='
    return f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="yt" xmlns:media="media">
    <author><uri>https://www.youtube.com/channel/test</uri></author>
    <entry><yt:videoId>{VIDEO}</yt:videoId><published>{ts}</published>
    <link href="https://www.youtube.com/{path}{VIDEO}"/>
    <media:group><media:description>{text}</media:description></media:group>
    </entry></feed>""".encode()


def page(video=VIDEO):
    item = {'lockupViewModel': {'contentType':'LOCKUP_CONTENT_TYPE_VIDEO', 'contentId':video}}
    tab = {'selected':True, 'endpoint':{'commandMetadata':{'webCommandMetadata':{'url':'/@example/videos'}}},
           'content':{'richGridRenderer':{'contents':[{'richItemRenderer':{'content':item}}]}}}
    data = {'contents':{'twoColumnBrowseResultsRenderer':{'tabs':[{'tabRenderer':tab}]}}}
    return ('var ytInitialData = '+json.dumps(data)+';').encode()


class Videos(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.send = AsyncMock()
        self.monitor = yt.Monitor(self.db,None,self.send,AsyncMock(),{'telegram':'online'})
        self.monitor.start -= 600

    async def scan(self, body, videos=None):
        self.monitor.read = AsyncMock(side_effect=[(body,{}),(videos or page(),{})])
        await self.monitor.scan('test','A & B')

    def test_urls(self):
        self.assertEqual(list(yt.raffles(UP+'?src=test '+CA+'.')),
                         [('upgrader','F5GJEA',UP),('caser','9VDUMK',CA)])
        self.assertFalse(list(yt.raffles('raffles.upgrader.best/anna raffles.caser.gg/all '
                                        'evilraffles.caser.gg/a/r/X0ABC6 raffles.upgrader.fake/r/123456')))

    async def test_exclude_shorts_streams_and_unknown_formats(self):
        await self.scan(xml(UP,short=True))
        self.monitor.read.assert_awaited_once()
        await self.scan(xml(UP),page('other_video'))
        with self.assertRaises((ValueError, IndexError)):
            await self.scan(xml(CA),b'blocked')
        await self.monitor.deliver()
        self.send.assert_not_awaited()

    async def test_startup_and_repost(self):
        await self.scan(xml(UP,age=3600))
        await self.scan(xml(UP.replace('.vip','.best')))
        await self.monitor.deliver()
        self.send.assert_not_awaited()

    async def test_send_and_routing(self):
        await self.scan(xml(UP+' '+CA+' '+UP))
        await self.monitor.deliver()
        await self.scan(xml(UP+' '+CA))
        await self.monitor.deliver()
        self.assertEqual(self.send.await_count,2)
        for call,site in zip(self.send.await_args_list,['upgrader','caser']):
            message = call.args[0]
            plain,_ = parse(message)
            self.assertTrue(bot.is_scanner_post(plain))
            self.assertEqual(bot.classify(plain),{site})
            self.assertIn('YouTube',plain)
            self.assertIn('A &amp; B',message)
            self.assertIn(VIDEO,message)
        self.assertTrue(yt.other_source(self.db,CA))

    async def test_failed_send_and_restart(self):
        await self.scan(xml(CA))
        self.send.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            await self.monitor.deliver()
        retry = yt.Monitor(self.db,None,AsyncMock(),AsyncMock(),{})
        await retry.deliver()
        await retry.deliver()
        retry.send.assert_awaited_once()

    async def test_other_source_first(self):
        with self.db:
            self.assertFalse(yt.other_source(self.db,CA))
        await self.scan(xml(CA.replace('.gg','.one')))
        await self.monitor.deliver()
        self.send.assert_not_awaited()

    async def test_feed_failure_isolated(self):
        self.monitor.read = AsyncMock(side_effect=[TimeoutError(),(xml(UP),{}),(page(),{})])
        with patch.object(yt,'CHANNELS',{'broken':'Unavailable','test':'Example'}):
            await self.monitor.cycle()
        self.send.assert_awaited_once()
        self.assertEqual(self.monitor.status['youtube_last_scan'],{'ok':1,'failed':1})
