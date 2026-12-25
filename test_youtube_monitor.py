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
        sleeper = patch.object(yt.asyncio, 'sleep', new=AsyncMock())
        sleeper.start()
        self.addCleanup(sleeper.stop)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.send = AsyncMock()
        self.monitor = yt.Monitor(self.db,None,self.send,AsyncMock(),{'telegram':'online'})
        self.monitor.start -= 600
        self.monitor.api_key = ''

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

    def uploads(self, channel='test', age='1 hour ago'):
        data = json.loads(page().decode().split(' = ')[1][:-1])
        data['metadata'] = {'channelMetadataRenderer':{'externalId':channel}}
        tab = data['contents']['twoColumnBrowseResultsRenderer']['tabs'][0]['tabRenderer']
        model = tab['content']['richGridRenderer']['contents'][0]['richItemRenderer']['content']['lockupViewModel']
        parts = [{'metadataParts':[{'accessibilityLabel':age}]}]
        model['metadata'] = {'lockupMetadataViewModel': {'metadata': {'contentMetadataViewModel': {'metadataRows':parts}}}}
        return ('var ytInitialData = '+json.dumps(data)+';').encode()

    def watch(self, channel='test', age=60, live=False):
        date = datetime.fromtimestamp(time.time()-age, timezone.utc).isoformat()
        data = {'videoDetails':{'channelId':channel,'videoId':VIDEO,'isLiveContent':live,
                                'shortDescription':CA.replace('.gg','.new')+' '+UP},
                'microformat':{'playerMicroformatRenderer':{'publishDate':date}}}
        return ('var ytInitialPlayerResponse = '+json.dumps(data)+';').encode()

    def unavailable(self, status=503):
        err=RuntimeError('HTTP unavailable')
        err.status=status
        return err

    async def test_public_fallback_confirms_video_identity_and_dedupes(self):
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(), (self.uploads(),{}), (self.watch(),{}),
                                                  self.unavailable(), (self.uploads(),{})])
        for _ in range(2):
            self.assertTrue(await self.monitor.check('test','A & B'))
            await self.monitor.deliver()
        self.assertEqual(self.send.await_count,2)
        self.assertTrue(any('raffles.caser.new' in call.args[0] for call in self.send.await_args_list))
        self.assertEqual(self.monitor.read.await_count,5)

    async def test_unverified_watch_pages_and_channel_fail_closed(self):
        for channel, watch in [('other', self.watch()), ('test', self.watch('other')), ('test', b'blocked')]:
            self.monitor.read = AsyncMock(side_effect=[self.unavailable(), (self.uploads(channel),{}), (watch,{})])
            self.assertFalse(await self.monitor.check('test','Author'))
        for watch in [self.watch(age=90000), self.watch(live=True)]:
            self.monitor.read = AsyncMock(side_effect=[self.unavailable(),(self.uploads(),{}),(watch,{})])
            await self.monitor.check('test','Author')
        await self.monitor.deliver()
        self.send.assert_not_awaited()

    async def test_old_uploads_need_no_watch_page_and_429_never_falls_back(self):
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(), (self.uploads(age='2 days ago'),{})])
        self.assertTrue(await self.monitor.check('test','Author'))
        self.assertEqual(self.monitor.read.await_count,2)
        self.monitor.read = AsyncMock(side_effect=self.unavailable(429))
        self.assertFalse(await self.monitor.check('test','Author'))
        self.assertGreater(self.monitor.pause_until,time.monotonic())
        self.monitor.read.assert_awaited_once()

    async def test_recovered_retries_update_channel_counts(self):
        self.monitor.read = AsyncMock(side_effect=[TimeoutError(),(xml(''),{})])
        with patch.object(yt, 'CHANNELS', {'test':'Author'}):
            await self.monitor.cycle()
            self.assertEqual(self.monitor.status['youtube_last_scan'], {'ok':0,'failed':1})
            self.monitor.retry['test'] = (1,0)
            await self.monitor.retry_failed(time.monotonic()+5)
            self.assertEqual(self.monitor.status['youtube_last_scan'], {'ok':1,'failed':0})
            self.assertEqual(self.monitor.status['youtube_errors'], {})

    async def test_removed_channels_wait_until_the_next_full_scan(self):
        message = {'alertRenderer': {'type': 'ERROR', 'text': {'simpleText': 'This channel has been terminated.'}}}
        removed = ('var ytInitialData = '+json.dumps({'alerts':[message]})).encode()
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(), (removed,{})])
        self.assertFalse(await self.monitor.check('test','Author'))
        self.assertNotIn('test', self.monitor.retry)
        self.assertEqual(self.monitor.outcomes['test'], 'UnavailableChannel')

    async def test_global_pause_resumes_at_next_channel(self):
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(429),(xml(''),{}),self.unavailable(429)])
        with patch.object(yt, 'CHANNELS', {'blocked':'B', 'test':'A'}):
            await self.monitor.cycle()
            self.monitor.pause_until = 0
            await self.monitor.cycle()
        self.assertEqual(self.monitor.outcomes['test'], 'feed')

    async def test_fallback_limit_does_not_block_feed_or_trigger_more_pages(self):
        err = self.unavailable(429)
        err.headers = {'Retry-After':'900'}
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(),self.unavailable(),(xml(''),{}),err])
        with patch.object(yt,'CHANNELS',{'first':'A','second':'B','test':'C'}):
            await self.monitor.cycle()
        self.assertEqual(self.monitor.read.await_count,4)
        self.assertTrue(all('/feeds/' in call.args[0] for call in self.monitor.read.await_args_list[:3]))
        self.assertEqual(self.monitor.pause_until,0)
        self.assertGreater(self.monitor.page_pause,time.monotonic()+895)
        self.assertEqual(self.monitor.status['youtube_stage_errors']['videos']['429'],1)
        self.assertEqual(self.monitor.status['youtube_last_scan'],{'ok':1,'failed':2})

    async def test_watch_rate_limit_keeps_feed_available(self):
        self.monitor.read = AsyncMock(side_effect=[self.unavailable(),(self.uploads(),{}),self.unavailable(429),(xml(''),{})])
        self.assertFalse(await self.monitor.check('test','Example'))
        self.assertTrue(await self.monitor.check('test','Example'))
        self.monitor.snapshot()
        self.assertEqual(self.monitor.status['youtube_stage_errors']['watch']['429'],1)
        self.assertEqual(self.monitor.pause_until,0)

    async def test_api_fallback_still_verifies_regular_videos(self):
        self.monitor.api_key='test-only'
        uid='UC'+'a'*22
        record={'snippet':{'playlistId':'UU'+uid[2:], 'videoOwnerChannelId':uid,'description':UP},
                'contentDetails':{'videoId':VIDEO,'videoPublishedAt':datetime.now(timezone.utc).isoformat()}}
        self.monitor.api_read=AsyncMock(return_value={'items':[record]})
        self.monitor.read=AsyncMock(side_effect=[self.unavailable(),(self.uploads(uid),{})])
        self.assertTrue(await self.monitor.check(uid,'good'))
        self.assertEqual(self.monitor.outcomes[uid],'api')
        await self.monitor.deliver()
        self.send.assert_awaited_once()
        self.assertFalse(self.monitor.api_due(uid))

    async def test_api_does_not_publish_unverified_upload(self):
        self.monitor.api_key='test-only'
        uid='UC'+'b'*22
        record={'snippet':{'playlistId':'UU'+uid[2:], 'videoOwnerChannelId':uid,'description':UP},
                'contentDetails':{'videoId':VIDEO,'videoPublishedAt':datetime.now(timezone.utc).isoformat()}}
        self.monitor.api_read=AsyncMock(return_value={'items':[record]})
        self.monitor.read=AsyncMock(side_effect=[self.unavailable(),(self.uploads(uid).replace(VIDEO.encode(), b'other_video'),{})])
        await self.monitor.check(uid,'bad')
        await self.monitor.deliver()
        self.send.assert_not_awaited()
