"""Atomic raffle reservations and a restart-safe Telegram outbox."""
import asyncio
from contextlib import closing
import logging
import re
import secrets
import sqlite3
import time

from delivery_rules import HARRY
import feed
import harrydropper
import scanner_stats
import youtube_monitor

log = logging.getLogger('group_delivery')
LINK = re.compile(
    r'(?<![\w./@=-])(?:https?://)?(?P<host>(?:[a-z0-9-]+\.)*(?P<site>upgrader|caser)\.[a-z]{2,63})/'
    r'(?:(?:[\w-]+/)?r/(?P<code>[\w-]{1,64})|(?P<partner>(?!r\b)[\w-]{1,64}))'
    r'(?=/?(?:$|[\s?#,;:!.)\]>"\x27*<|]))', re.I | re.ASCII)


def links(text):
    for site, code, url in harrydropper.giveaways(text):
        yield site, 'id:' + code, url
    for match in LINK.finditer(text):
        site = match['site'].lower()
        host = match['host'].lower()
        if not host.startswith('raffles.') and not (site == 'upgrader' and match['code']):
            continue
        if match['partner'] and host.count('.') != 2:
            continue
        url = 'https://' + match[0].split('://')[-1]
        if match['code']:
            yield site, 'id:' + match['code'].upper(), url
        else:
            yield site, 'page:' + match['partner'].lower(), url


def init(db):
    youtube_monitor.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS harry_checks(
        code TEXT PRIMARY KEY, body TEXT NOT NULL, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS group_outbox(
        token INTEGER PRIMARY KEY, body TEXT NOT NULL, attempts INTEGER DEFAULT 0,
        due REAL DEFAULT 0, yt_site TEXT, yt_code TEXT)""")
    db.execute("""CREATE INDEX IF NOT EXISTS raffle_history
                  ON raffles(site,raffle_id COLLATE NOCASE,id DESC)""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='raffle_history_migrated'").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE raffle_history_migrated(version INTEGER)")
        for row_id, url in db.execute(
                "SELECT id,raffle_url FROM raffles WHERE site IN ('caser','upgrader')"):
            for site, key, _ in links(url or ''):
                if key.startswith('id:'):
                    db.execute("INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'external')",
                               (site, key[3:]))
                else:
                    db.execute('UPDATE raffles SET raffle_id=? WHERE id=?', (key, row_id))


def reserve(db, channel, site, key, url):
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    if key.startswith('id:'):
        accepted = db.execute(
            "INSERT OR IGNORE INTO yt_raffles(site,code,state) VALUES(?,?,'external')",
            (site, key[3:])).rowcount
        if not accepted:
            scanner_stats.record(db, 'repeat', site)
            return False
    else:
        row = db.execute("""SELECT id,first_seen FROM raffles
            WHERE site=? AND raffle_id=? COLLATE NOCASE ORDER BY id DESC LIMIT 1""",
            (site, key)).fetchone()
        if row:
            cooldown = 1800 if site == 'betboom' else 14400
            elapsed = db.execute("SELECT strftime('%s',?)-strftime('%s',?)", (stamp, row[1])).fetchone()[0]
            if elapsed is not None and 0 <= elapsed < cooldown:
                db.execute("UPDATE raffles SET last_seen=?,message_count=coalesce(message_count,0)+1 WHERE id=?",
                           (stamp, row[0]))
                scanner_stats.record(db, 'repeat', site)
                return False
    db.execute("""INSERT INTO raffles(channel,site,raffle_url,raffle_id,first_seen,last_seen)
                  VALUES(?,?,?,?,?,?)""", (channel, site, url, key, stamp, stamp))
    scanner_stats.record(db, 'raffle', site)
    return True


def put(db, body, site=None, code=None):
    db.execute('INSERT INTO group_outbox(token,body,yt_site,yt_code) VALUES(?,?,?,?)',
               (secrets.randbits(63) or 1, body, site, code))


async def telegram_send(client, destination, body, token, peer=None):
    from telethon.extensions.html import parse
    from telethon.errors import RandomIdDuplicateError
    from telethon.tl.functions.messages import SendMessageRequest
    text, entities = parse(body)
    if peer is None:
        peer = await client.get_input_entity(destination)
    try:
        await client(SendMessageRequest(peer=peer, message=text, entities=entities,
                                        random_id=token, no_webpage=True))
    except RandomIdDuplicateError:
        log.info('Telegram already accepted queued message')


class Outbox:
    def __init__(self, path, send, persist=None, status=None, group_enabled=None, personal_enqueue=None):
        self.path, self.send, self.persist = path, send, persist
        self.status = status if status is not None else {}
        self.group_enabled = group_enabled or (lambda site: site not in HARRY)
        self.personal_enqueue = personal_enqueue
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.harry_wake = asyncio.Event()
        self.blocked = 0
        self.journal = None

    def private_promo(self, body, key=None):
        if not self.personal_enqueue:
            return False
        for site in ('magicdrop', 'jabka', 'dast.skin'):
            if ('<b>' + site + ' · ') in body.partition('\n')[0].lower() and not self.group_enabled(site):
                self.personal_enqueue(body, {site}, key or 'promo:' + body)
                return True
        return False

    def enqueue(self, bodies):
        direct = []
        with closing(sqlite3.connect(self.path)) as db, db:
            for body in bodies:
                if not self.private_promo(body):
                    put(db, body)
                    if self.personal_enqueue and body.startswith(('🪄 <b>MagicDrop ·', '🔓 <b>MagicDrop ·')):
                        direct.append(body)
        self.wake.set()
        # Reserve deliveries in this same event-loop turn, before the group can echo.
        # The public queue remains independent if private routing fails.
        for body in direct:
            try:
                from telethon.extensions.html import parse
                key = feed.magic_delivery_key(parse(body)[0])
                if key:
                    added = self.personal_enqueue(body, {'magicdrop'}, key)
                    log.info('MagicDrop direct queued recipients=%s', added)
            except Exception as exc:
                log.warning('MagicDrop direct queue failed, using group echo: %s', type(exc).__name__)

    async def cs2gold(self, body, token):
        if self.personal_enqueue:
            self.personal_enqueue(body, {'cs2gold'}, 'cs2gold:' + str(-token))
        if self.group_enabled('cs2gold'):
            await self.send(body, token)

    def check_harry(self, db, code, body):
        # Reserve the lookup in the same transaction as the cross-source ID.
        db.execute("INSERT OR IGNORE INTO harry_checks(code,body) VALUES(?,?)", (str(code), body))
        self.harry_wake.set()

    def route_harry(self, db, code, body, *, rule):
        # A stable key in the bot DB also protects against a scanner checkpoint replay.
        if self.personal_enqueue is None:
            raise RuntimeError('Personal delivery is unavailable')
        if rule not in HARRY:
            raise ValueError('Invalid HarryDropper rule')
        self.personal_enqueue(body, {'harrydropper'}, 'harrydropper:' + str(code), harry_rule=rule)
        if self.group_enabled(rule):
            put(db, body, rule, str(code))
            self.wake.set()

    def harry_site(self, db, code, name, body, *, rule):
        url = 'https://harrydropper.io/giveaway/' + str(code)
        with db:
            if not reserve(db, name, 'harrydropper', 'id:' + str(code), url):
                return False
            self.route_harry(db, code, body, rule=rule)
        return True

    def raffles(self, text, platform, name, wheels, origin=None):
        items = list(links(text)) + [('betboom', key, url) for key, url in wheels]
        if not items:
            return 0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            accepted = []
            personal_count = 0
            for site, key, url in items:
                if reserve(db, name, site, key, url):
                    if site == 'harrydropper':
                        self.check_harry(db, key[3:], feed.raffle('HarryDropper', url, platform, name, origin))
                        personal_count += 1
                    else:
                        accepted.append({'site': feed.raffle_site(site), 'url': url})
                elif self.journal:
                    self.journal.record(feed.raffle(feed.raffle_site(site), url, platform, name, origin),
                                        '—', 'Дубль')
            # Keep enabled sites in the public outbox. Disabled sites bypass the
            # group and are queued directly for users who selected that site.
            enabled = [item for item in accepted if self.group_enabled(item['site'].lower())]
            private = [item for item in accepted if not self.group_enabled(item['site'].lower())]
            for body in feed.raffle_posts(enabled, platform, name, origin):
                put(db, body)
            if private and self.personal_enqueue:
                for index, body in enumerate(feed.raffle_posts(private, platform, name, origin)):
                    sites = {item['site'].lower() for item in private}
                    self.personal_enqueue(
                        body,
                        ({'betboom'} if body.startswith('🎡') else sites - {'betboom'}),
                        f"raffle:{platform}:{name}:{origin or ''}:{','.join(sorted(item['url'] for item in private))}:{index}",
                    )
        if accepted:
            if enabled:
                self.wake.set()
            log.info('Queued raffles source=%s count=%d', platform, len(accepted))
        return len(accepted) + personal_count

    async def flush(self):
        async with self.lock:
            if time.time() < self.blocked:
                return
            with closing(sqlite3.connect(self.path)) as db:
                rows = db.execute('SELECT token,body,attempts,yt_site,yt_code FROM group_outbox WHERE due<=? ORDER BY due,rowid LIMIT 20',
                                  (time.time(),)).fetchall()
                if rows:
                    self.status['group_pending'] = db.execute('SELECT count(*) FROM group_outbox').fetchone()[0]
                    staged = time.monotonic()
                    if self.persist:
                        await self.persist()
                    saved = time.monotonic()
                for token, body, attempts, site, code in rows:
                    if time.time() < self.blocked:
                        break
                    try:
                        sending = time.monotonic()
                        # Old deployments may have left a public HarryDropper post pending.
                        if site in HARRY:
                            if self.group_enabled(site):
                                await asyncio.wait_for(self.send(body, token), timeout=45)
                        elif site == 'harrydropper' or body.startswith('🎁 <b>HarryDropper ·'):
                            old_code = code or next(harrydropper.giveaways(body))[1]
                            with db:
                                self.check_harry(db, old_code, body)
                        else:
                            await asyncio.wait_for(self.send(body, token), timeout=45)
                    except Exception as exc:
                        wait = getattr(exc, 'seconds', 0) or 0
                        delay = max(wait, min(300, 2 ** min(attempts, 9)))
                        if wait:
                            self.blocked = time.time() + wait
                        with db:
                            db.execute('UPDATE group_outbox SET attempts=attempts+1,due=? WHERE token=?',
                                       (time.time()+delay, token))
                        log.warning('Group delivery retry in %ds: %s', delay, type(exc).__name__)
                    else:
                        with db:
                            if site:
                                db.execute("UPDATE yt_raffles SET state='sent' WHERE site=? AND code=?",
                                           ('harrydropper' if site in HARRY else site, code))
                            db.execute('DELETE FROM group_outbox WHERE token=?', (token,))
                        log.info('Group delivery confirmed after %d retries save=%.3fs wait=%.3fs send=%.3fs',
                                 attempts, saved-staged, sending-saved, time.monotonic()-sending)
                self.status['group_pending'] = db.execute('SELECT count(*) FROM group_outbox').fetchone()[0]
                if rows and self.persist:
                    await self.persist()

    async def run(self):
        while True:
            self.wake.clear()
            try:
                await self.flush()
            except Exception as exc:
                log.warning('Group queue retry: %s', type(exc).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1 if self.status.get('group_pending') else 10)
            except asyncio.TimeoutError:
                pass
