"""Public upload feeds. Only confirmed regular videos can publish raffle IDs."""
import asyncio
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import feed
import scanner_stats

CHANNELS = json.loads(Path(__file__).with_name('youtube_channels.json').read_text(encoding='utf8'))
SITES = {
    'upgrader': {'best', 'pro', 'vip', 'life', 'new', 'is', 'art', 'gg'},
    'caser': {'gg', 'one', 'to', 'pro', 'vip'},
}
LINK = re.compile(
    r'(?<![\w.@/-])(?:https?://)?(raffles\.(upgrader|caser)\.([a-z]+)/'
    r'(?:[\w-]+/)?r/([a-z0-9_-]{4,64}))(?=$|[\s?#,;:!.)\]>"\x27]|/(?:$|\s))',
    re.I | re.ASCII)
log = logging.getLogger('youtube')
INTERVAL = 600


def raffles(text):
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


def regular_ids(html):
    # Restrict detection to the selected Videos tab. Never use recommendations.
    data = json.JSONDecoder().raw_decode(html.split('var ytInitialData = ', 1)[1])[0]
    tabs = data['contents']['twoColumnBrowseResultsRenderer']['tabs']
    for tab in tabs:
        view = tab.get('tabRenderer', {})
        path = view.get('endpoint', {}).get('commandMetadata', {}).get('webCommandMetadata', {}).get('url', '')
        if view.get('selected') and path.endswith('/videos'):
            ids = set()
            for row in view['content']['richGridRenderer']['contents']:
                item = row.get('richItemRenderer', {}).get('content', {})
                video = item.get('videoRenderer', {}).get('videoId')
                model = item.get('lockupViewModel', {})
                if model.get('contentType') == 'LOCKUP_CONTENT_TYPE_VIDEO':
                    video = model.get('contentId')
                if video:
                    ids.add(video)
            if ids:
                return ids
    raise ValueError('Cannot verify regular uploads')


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
        if row and row[0] in ('pending', 'sent'):
            return True
        db.execute("INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'external')", (site, code))
    return False


class Monitor:
    def __init__(self, db, session, send, persist, status):
        self.db, self.session, self.send = db, session, send
        self.persist, self.status = persist, status
        self.start = init(db)
        self.cache = {}
        status.update(youtube_channels=len(CHANNELS), youtube_interval=INTERVAL)

    async def read(self, url, headers):
        async with self.session.get(url, headers=headers, timeout=15) as r:
            if r.status == 304:
                return None, {}
            r.raise_for_status()
            body = await r.read()
            return body, {'If-None-Match': r.headers['ETag']} if r.headers.get('ETag') else {}

    async def scan(self, uid, author):
        body, headers = await self.read('https://www.youtube.com/feeds/videos.xml?channel_id='+uid,
                                        self.cache.get(uid, {}))
        if body is None:
            return
        candidates = []
        now = time.time()
        with self.db:
            for ts, video, (site, code, url) in entries(body, uid):
                if ts <= self.start:
                    self.db.execute("INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'old')",
                                    (site, code))
                elif now-86400 <= ts <= now and not self.db.execute(
                        'SELECT 1 FROM yt_raffles WHERE site=? AND code=?', (site, code)).fetchone():
                    candidates.append((site, code, video, url))
        if candidates:
            page, _ = await self.read('https://www.youtube.com/channel/'+uid+'/videos', {})
            ids = await asyncio.to_thread(regular_ids, page.decode('utf8'))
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
        if rows:
            await self.persist()
        for site, code, video, url, author in rows:
            text = feed.raffle(site.capitalize(), url, 'YOUTUBE', author,
                               'https://www.youtube.com/watch?v='+video)
            await self.send(text)
            with self.db:
                self.db.execute("UPDATE yt_raffles SET state='sent' WHERE site=? AND code=?", (site, code))
                scanner_stats.record(self.db, 'raffle', site)
            await self.persist()
            log.info('YouTube delivered %s %s video=%s', site, code, video)

    async def cycle(self):
        retry_after = 0
        counts = {'ok': 0, 'failed': 0}
        self.status['youtube_scan'] = counts
        for uid, author in CHANNELS.items():
            try:
                await self.scan(uid, author)
                counts['ok'] += 1
            except Exception as exc:
                counts['failed'] += 1
                if counts['failed'] <= 3:
                    log.warning('YouTube check %s failed: %s %s', uid, type(exc).__name__, getattr(exc, 'status', ''))
                if getattr(exc, 'status', None) == 429:
                    break
            if time.monotonic() >= retry_after and self.status.get('telegram') == 'online' and self.db.execute(
                    "SELECT 1 FROM yt_raffles WHERE state='pending'").fetchone():
                try:
                    await self.deliver()
                except Exception as exc:
                    log.warning('YouTube delivery deferred: %s', type(exc).__name__)
                    retry_after = time.monotonic() + max(30, getattr(exc, 'seconds', 0))
            await asyncio.sleep(.3)
        await self.persist()
        totals = dict(self.db.execute('SELECT state, count(*) FROM yt_raffles GROUP BY state'))
        self.status.update(youtube_checked_at=int(time.time()), youtube_last_scan=counts,
                           youtube_raffles=totals)
        log.info('YouTube scan %s', counts)

    async def run(self):
        while True:
            started = time.monotonic()
            try:
                await self.cycle()
            except Exception as exc:
                log.warning('YouTube retry: %s', type(exc).__name__)
            await asyncio.sleep(max(30, INTERVAL - (time.monotonic()-started)))
