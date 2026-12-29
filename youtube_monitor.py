"""Public upload feeds. Only confirmed regular videos can publish raffle IDs."""
import asyncio
from collections import Counter
from bandwidth import traffic
import json
import logging
import os
from email.utils import parsedate_to_datetime
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import feed
import harrydropper
import scanner_stats

CHANNELS = json.loads(Path(__file__).with_name('youtube_channels.json').read_text(encoding='utf8'))
SITES = {
    'upgrader': {'best', 'pro', 'vip', 'life', 'new', 'is', 'art', 'gg'},
    'caser': {'gg', 'one', 'new', 'to', 'pro', 'vip'},
}
LINK = re.compile(
    r'(?<![\w.@/-])(?:https?://)?(raffles\.(upgrader|caser)\.([a-z]+)/'
    r'(?:[\w-]+/)?r/([a-z0-9_-]{4,64}))(?=$|[\s?#,;:!.)\]>"\x27]|/(?:$|\s))',
    re.I | re.ASCII)
log = logging.getLogger('youtube')
INTERVAL = 600


def raffles(text):
    yield from harrydropper.giveaways(text)
    for m in LINK.finditer(text):
        site = m[2].lower()
        if m[3].lower() in SITES[site]:
            yield site, m[4].upper(), 'https://' + m[1]


def entries(xml, uid):
    root = ET.fromstring(xml)
    if not root.tag.endswith('}feed') or root.findtext('{*}author/{*}uri', '').split('/')[-1] != uid:
        raise ValueError('Unexpected channel feed')
    for item in root.findall('{*}entry'):
        video = item.findtext('{*}videoId', '')
        alt = item.find('{*}link')
        if not re.fullmatch(r'[\w-]{11}', video, re.ASCII) or alt is None:
            continue
        if alt.get('href') != 'https://www.youtube.com/watch?v=' + video:
            continue
        try:
            published = datetime.fromisoformat(item.findtext('{*}published', '')).timestamp()
        except ValueError:
            continue
        for link in raffles(item.findtext('.//{*}description') or ''):
            yield published, video, link


def retry_delay(exc):
    value = (getattr(exc, 'headers', None) or {}).get('Retry-After', '')
    try:
        return int(value) if value.isdigit() else max(0, parsedate_to_datetime(value).timestamp()-time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


class PagePaused(RuntimeError):
    pass


class UnavailableChannel(ValueError):
    """The public channel page explicitly reports that the channel was removed."""


def uploads(html, uid=None):
    # Only the selected Videos tab is authoritative, never recommendations.
    data = json.JSONDecoder().raw_decode(html.split('var ytInitialData = ', 1)[1])[0]
    for item in data.get('alerts', []):
        alert = item.get('alertRenderer', {})
        label = alert.get('text', {}).get('simpleText', '').lower()
        if alert.get('type') == 'ERROR' and ('terminated' in label or 'channel has been removed' in label):
            raise UnavailableChannel()
    if uid and data.get('metadata', {}).get('channelMetadataRenderer', {}).get('externalId') != uid:
        raise ValueError('Unexpected channel page')
    tabs = data['contents']['twoColumnBrowseResultsRenderer']['tabs']
    for tab in tabs:
        view = tab.get('tabRenderer', {})
        path = view.get('endpoint', {}).get('commandMetadata', {}).get('webCommandMetadata', {}).get('url', '')
        if not view.get('selected') or not path.endswith('/videos'):
            continue
        videos = {}
        for row in view['content']['richGridRenderer']['contents']:
            item = row.get('richItemRenderer', {}).get('content', {})
            classic = item.get('videoRenderer', {})
            video = classic.get('videoId')
            labels = [classic.get('publishedTimeText', {}).get('simpleText', '')]
            model = item.get('lockupViewModel', {})
            if model.get('contentType') == 'LOCKUP_CONTENT_TYPE_VIDEO':
                video = model.get('contentId')
                metadata = model.get('metadata', {}).get('lockupMetadataViewModel', {}).get('metadata', {})
                for group in metadata.get('contentMetadataViewModel', {}).get('metadataRows', []):
                    for part in group.get('metadataParts', []):
                        labels.extend([part.get('accessibilityLabel', ''), part.get('text', {}).get('content', '')])
            if video and re.fullmatch(r'[\w-]{11}', video, re.ASCII):
                # Do not infer publication time from relative labels. They can only
                # rule out old uploads. The watch page supplies the exact time.
                videos[video] = not any(re.fullmatch(
                    r'[1-9]\d*\s*(?:days?|weeks?|months?|years?|d|w|mo|y) ago', text or '', re.I)
                    for text in labels)
        if videos:
            return videos
    raise ValueError('Cannot verify regular uploads')


def regular_ids(html):
    return set(uploads(html))


def watch_description(html, uid, video):
    data = json.JSONDecoder().raw_decode(html.split('var ytInitialPlayerResponse = ', 1)[1])[0]
    details = data['videoDetails']
    if details.get('channelId') != uid or details.get('videoId') != video:
        raise ValueError('Unexpected video')
    if details.get('isLiveContent') or details.get('isUpcoming'):
        return None
    stamp = datetime.fromisoformat(data['microformat']['playerMicroformatRenderer']['publishDate'])
    if stamp.tzinfo is None or not isinstance(details.get('shortDescription'), str):
        raise ValueError('Incomplete public video metadata')
    return stamp.timestamp(), list(raffles(details['shortDescription']))


def init(db):
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS yt_start (singleton INTEGER PRIMARY KEY, stamp REAL)')
        db.execute('INSERT OR IGNORE INTO yt_start VALUES(1,?)', (time.time(),))
        db.execute("""CREATE TABLE IF NOT EXISTS yt_raffles(
            site TEXT, code TEXT, state TEXT, video TEXT, url TEXT, author TEXT,
            PRIMARY KEY(site,code))""")
    return db.execute('SELECT stamp FROM yt_start WHERE singleton=1').fetchone()[0]


def other_source(db, url):
    """Share direct IDs with the existing scanner without changing partner-page cooldowns."""
    for site, code, _ in raffles(url):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='yt_raffles'").fetchone():
            break
        row = db.execute('SELECT state FROM yt_raffles WHERE site=? AND code=?', (site, code)).fetchone()
        if row and row[0] in ('pending', 'sent', 'external', 'queued', 'old'):
            return True
        db.execute("INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'external')", (site, code))
    return False


class Monitor:
    def __init__(self, db, session, send, persist, status, outbox=None):
        self.outbox = outbox
        self.retry = {}
        self.pause_until = 0
        self.db, self.session, self.send = db, session, send
        self.persist, self.status = persist, status
        self.start = init(db)
        self.cache = {}
        self.watch_cache = {}
        self.outcomes = {}
        self.cursor = 0
        self.feed_errors = Counter()
        self.stage_errors = {}
        self.stage = 'feed'
        self.page_pause = self.api_pause = self.next_page = 0
        self.api_key = os.getenv('YOUTUBE_API_KEY', '').strip()
        self.deferred = None
        self.page_budget = 60
        self.fallback_cursor = 0
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS yt_api_checks(uid TEXT PRIMARY KEY, stamp REAL)')
        status.update(youtube_channels=len(CHANNELS), youtube_interval=INTERVAL)

    async def read(self, url, headers):
        async with self.session.get(url, headers=headers, timeout=15) as r:
            if r.status == 304:
                return None, {}
            r.raise_for_status()
            body = await r.read()
            return body, {'If-None-Match': r.headers['ETag']} if r.headers.get('ETag') else {}

    async def page(self, stage, url, headers):
        self.stage = stage
        now = time.monotonic()
        if now < self.page_pause or self.page_budget <= 0:
            raise PagePaused()
        if self.next_page > now:
            await asyncio.sleep(self.next_page-now)
        self.next_page = time.monotonic() + 2
        self.page_budget -= 1
        return await self.read(url, headers)

    def api_due(self, uid):
        if not self.api_key or self.api_pause > time.monotonic() or not re.fullmatch(r'UC[\w-]{22}', uid, re.ASCII):
            return False
        # One playlistItems call per channel per 30 min, even after restarts.
        # 157 channels x 48 = 7536 units/day maximum at the current channel count.
        row = self.db.execute('SELECT stamp FROM yt_api_checks WHERE uid=?', (uid,)).fetchone()
        return not row or time.time()-row[0] >= max(1800, len(CHANNELS)*10)

    async def api_read(self, playlist):
        params = {'part':'snippet,contentDetails','playlistId':playlist,'maxResults':'50',
                  'fields':'items(snippet(playlistId,videoOwnerChannelId,description),contentDetails(videoId,videoPublishedAt))'}
        async with self.session.get('https://www.googleapis.com/youtube/v3/playlistItems',
                                    params=params, headers={'X-Goog-Api-Key':self.api_key},
                                    allow_redirects=False, timeout=15) as response:
            response.raise_for_status()
            return await response.json()

    async def scan_api(self, uid, author):
        self.stage = 'api'
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO yt_api_checks VALUES(?,?)', (uid,time.time()))
        playlist = 'UU'+uid[2:]
        result = await self.api_read(playlist)
        if not isinstance(result.get('items'), list):
            raise ValueError('Invalid playlist')
        links = []
        for item in result['items']:
            snippet, details = item['snippet'], item['contentDetails']
            if snippet.get('playlistId') != playlist or snippet.get('videoOwnerChannelId') != uid:
                raise ValueError('Unexpected upload owner')
            video = details['videoId']
            stamp = datetime.fromisoformat(details['videoPublishedAt'])
            if not stamp.tzinfo or not re.fullmatch(r'[\w-]{11}', video, re.ASCII):
                raise ValueError('Incomplete upload')
            links.extend((stamp.timestamp(), video, link) for link in raffles(snippet['description']))
        await self.store_links(uid, author, links, {}, verify_owner=True)
        return 'api'

    async def fallback(self, uid, author):
        if self.api_due(uid):
            return await self.scan_api(uid, author)
        return await self.scan_public(uid, author)

    async def scan_public(self, uid, author):
        # Keep this public fallback sequential. Never use it after access denials
        # or rate limits. Reject uncertain pages instead of treating them as empty.
        page, _ = await self.page('videos', 'https://www.youtube.com/channel/'+uid+'/videos?hl=en',
                                  {'Accept-Language': 'en-US,en;q=0.9'})
        videos = await asyncio.to_thread(uploads, page.decode('utf8'), uid)
        now = time.time()
        checked = 0
        for video, recent in videos.items():
            if not recent or self.watch_cache.get((uid, video), 0) > now:
                continue
            if checked >= 12:
                raise ValueError('Too many unverified uploads')
            checked += 1
            page, _ = await self.page('watch', 'https://www.youtube.com/watch?v='+video+'&hl=en', {})
            info = await asyncio.to_thread(watch_description, page.decode('utf8'), uid, video)
            if info:
                published, links = info
                if published > now:
                    continue
                if published < now-86400:
                    self.watch_cache[uid, video] = now + 86400
                    continue
                state = 'pending' if published > self.start else 'old'
                with self.db:
                    for site, code, url in links:
                        self.db.execute("INSERT OR IGNORE INTO yt_raffles VALUES(?,?,?,?,?,?)",
                                        (site, code, state, video, url, author))
            # Refresh recent descriptions periodically in case the author edits.
            self.watch_cache[uid, video] = now + 1800
        return 'public'

    async def scan(self, uid, author):
        try:
            body, headers = await self.read('https://www.youtube.com/feeds/videos.xml?channel_id='+uid,
                                            self.cache.get(uid, {}))
        except Exception as exc:
            status = getattr(exc, 'status', None)
            self.feed_errors[str(status or type(exc).__name__)] += 1
            if status not in (500, 502, 503, 504):
                raise
            if self.deferred is not None:
                self.deferred.append((uid, author))
                raise
            if not self.api_due(uid) and (time.monotonic() < self.page_pause or self.page_budget <= 0):
                raise
            return await self.fallback(uid, author)
        if body is None:
            return
        await self.store_links(uid, author, entries(body, uid), headers)

    async def store_links(self, uid, author, links, headers, verify_owner=False):
        candidates = []
        now = time.time()
        with self.db:
            for ts, video, (site, code, url) in links:
                if ts <= self.start:
                    self.db.execute("INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'old')",
                                    (site, code))
                elif now-86400 <= ts <= now and not self.db.execute(
                        'SELECT 1 FROM yt_raffles WHERE site=? AND code=?', (site, code)).fetchone():
                    candidates.append((site, code, video, url))
        if candidates:
            page, _ = await self.page('verify', 'https://www.youtube.com/channel/'+uid+'/videos', {})
            ids = await asyncio.to_thread(uploads, page.decode('utf8'), uid if verify_owner else None)
            with self.db:
                for site, code, video, url in candidates:
                    if video in ids:
                        self.db.execute("INSERT OR IGNORE INTO yt_raffles VALUES(?,?,'pending',?,?,?)",
                                        (site, code, video, url, author))
            # Retry if YouTube has not indexed the video yet.
            self.cache.pop(uid, None)
        else:
            self.cache[uid] = headers

    async def deliver(self):
        rows = self.db.execute("SELECT site,code,video,url,author FROM yt_raffles WHERE state='pending'").fetchall()
        if rows and self.outbox is None:
            await self.persist()
        for site, code, video, url, author in rows:
            text = feed.raffle(feed.raffle_site(site), url, 'YOUTUBE', author,
                               'https://www.youtube.com/watch?v='+video)
            if site == 'harrydropper':
                if self.outbox is None:
                    continue
            elif self.outbox is None:
                await self.send(text)
            with self.db:
                if site == 'harrydropper':
                    self.outbox.check_harry(self.db, code, text)
                queued = self.outbox is not None and site != 'harrydropper'
                if queued:
                    if not self.outbox.group_enabled(site) and self.outbox.personal_enqueue:
                        self.outbox.personal_enqueue(text, {site}, f'youtube:{site}:{code}')
                        queued = False
                    else:
                        from raffle_delivery import put
                        put(self.db, text, site, code)
                        self.outbox.wake.set()
                self.db.execute('UPDATE yt_raffles SET state=? WHERE site=? AND code=?',
                                ('queued' if queued else 'sent', site, code))
                scanner_stats.record(self.db, 'raffle', site)
            await self.persist()
            log.info('YouTube %s %s %s video=%s', 'queued' if self.outbox else 'delivered', site, code, video)

    def snapshot(self):
        failed = Counter(v for v in self.outcomes.values() if v not in ('feed', 'public', 'api'))
        counts = {'ok': len(self.outcomes)-sum(failed.values()), 'failed': sum(failed.values())}
        self.status.update(youtube_scan=counts, youtube_retries=len(self.retry),
                           youtube_fallback_ok=sum(v == 'public' for v in self.outcomes.values()),
                           youtube_api_ok=sum(v == 'api' for v in self.outcomes.values()),
                           youtube_api_enabled=bool(self.api_key),
                           youtube_stage_errors={k:dict(v) for k,v in self.stage_errors.items()},
                           youtube_page_pause_seconds=max(0, int(self.page_pause-time.monotonic())),
                           youtube_errors=dict(failed), youtube_feed_errors=dict(self.feed_errors))
        return counts

    async def check(self, uid, author, fallback=False):
        self.stage = 'feed'
        try:
            result = await self.fallback(uid, author) if fallback else await self.scan(uid, author)
        except Exception as exc:
            status = getattr(exc, 'status', None)
            self.outcomes[uid] = str(status or type(exc).__name__)
            self.stage_errors.setdefault(self.stage, Counter())[self.outcomes[uid]] += 1
            if self.stage == 'api' and status in (400, 401, 403):
                self.api_pause = time.monotonic()+max(3600, retry_delay(exc))
            if status in (404, 410) or isinstance(exc, UnavailableChannel):
                self.retry.pop(uid, None)
            else:
                attempt = self.retry.get(uid, (0, 0))[0] + 1
                delay = min(600, 30 * 2 ** min(attempt - 1, 5))
                if status == 429:
                    wait = max(120, delay, retry_delay(exc))
                    if self.stage == 'feed':
                        delay = wait
                        self.pause_until = time.monotonic()+wait
                    elif self.stage == 'api':
                        self.api_pause = time.monotonic()+wait
                    else:
                        self.page_pause = time.monotonic()+max(600, wait)
                    log.warning('YouTube limit stage=%s retry_after=%ss', self.stage, wait)
                self.retry[uid] = (attempt, time.monotonic() + delay)
            if len(self.retry) <= 3:
                log.warning('YouTube check %s failed: %s %s', uid, type(exc).__name__, status)
            return False
        self.retry.pop(uid, None)
        self.outcomes[uid] = result or 'feed'
        return True

    async def pending(self):
        if self.status.get('telegram') == 'online' and self.db.execute(
                "SELECT 1 FROM yt_raffles WHERE state='pending'").fetchone():
            await self.deliver()

    async def cycle(self):
        self.outcomes.clear()
        self.feed_errors.clear()
        self.stage_errors.clear()
        self.deferred = []
        self.page_budget = 60
        self.watch_cache = {key: due for key, due in self.watch_cache.items() if due > time.time()}
        self.snapshot()
        channels = list(CHANNELS.items())
        # A global pause must not permanently starve channels at the end.
        for _ in channels:
            if time.monotonic() < self.pause_until:
                break
            uid, author = channels[self.cursor % len(channels)]
            self.cursor = (self.cursor + 1) % len(channels)
            await self.check(uid, author)
            self.snapshot()
            await self.pending()
            await asyncio.sleep(.3)
        queue, self.deferred = self.deferred, None
        # Only after completing the RSS pass, spend a bounded number of page
        # requests. A fallback limit must never starve unrelated feeds.
        if queue:
            offset = self.fallback_cursor % len(queue)
            for uid, author in queue[offset:] + queue[:offset]:
                if time.monotonic() < self.pause_until:
                    break
                if not self.api_due(uid) and (time.monotonic() < self.page_pause or self.page_budget <= 0):
                    continue
                self.fallback_cursor += 1
                await self.check(uid, author, fallback=True)
                self.snapshot()
                await self.pending()
                await asyncio.sleep(.3)
        await self.pending()
        await self.persist()
        totals = dict(self.db.execute('SELECT state, count(*) FROM yt_raffles GROUP BY state'))
        counts = self.snapshot()
        self.status.update(youtube_checked_at=int(time.time()), youtube_last_scan=counts,
                           youtube_retries=len(self.retry), youtube_raffles=totals)
        log.info('YouTube scan %s public=%s remaining=%s feed_errors=%s', counts,
                 self.status['youtube_fallback_ok'], self.status['youtube_errors'], dict(self.feed_errors))

    async def retry_failed(self, deadline):
        # Limit retries to one extra full sweep during a service-wide outage.
        budget = len(CHANNELS)
        while budget and self.retry and time.monotonic() < deadline:
            now = time.monotonic()
            due = max(self.pause_until, min(t for _, t in self.retry.values()))
            if due > now:
                await asyncio.sleep(min(deadline, due) - now)
                continue
            for uid, (_, when) in list(self.retry.items()):
                if not budget or time.monotonic() >= deadline or time.monotonic() < self.pause_until:
                    break
                if when <= now:
                    budget -= 1
                    await self.check(uid, CHANNELS[uid])
                    self.status['youtube_last_scan'] = self.snapshot()
                    await self.pending()
                    await asyncio.sleep(.3)

    async def run(self):
        while True:
            self.status['youtube_interval'] = INTERVAL * traffic.factor
            deadline = time.monotonic() + self.status['youtube_interval']
            try:
                await self.cycle()
                await self.retry_failed(deadline)
            except Exception as exc:
                log.warning('YouTube retry: %s', type(exc).__name__)
            await asyncio.sleep(max(1, max(self.pause_until, deadline) - time.monotonic()))
