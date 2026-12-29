"""Permanent cross-platform DogDrop and 100Skins giveaway deduplication and delivery."""
import asyncio
import logging
import re
import secrets
import sqlite3
from contextlib import closing
from urllib.parse import parse_qs, urlsplit


URL_PATTERN = re.compile(
    r'''(?<![\w./@-])(?:https?://)?(?:www\.)?dogdrop\.io/\?[^\s<>"'\])}]*''',
    re.IGNORECASE,
)
ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def extract(text):
    found = {}
    for match in URL_PATTERN.finditer(text or ''):
        raw = match.group().rstrip('.,!:;*')
        parsed = urlsplit(raw if '://' in raw else 'https://' + raw)
        if parsed.hostname not in {'dogdrop.io', 'www.dogdrop.io'} or parsed.path != '/':
            continue
        values = parse_qs(parsed.query, keep_blank_values=True).get('g', [])
        if not values or not ID_PATTERN.fullmatch(values[0]):
            continue
        giveaway_id = values[0]
        found.setdefault(giveaway_id, f'https://dogdrop.io/?g={giveaway_id}')
    return list(found.items())


SKINS_URL = re.compile(
    r"(?<![\w./@=-])(?:https?://)?(?:[a-z0-9][a-z0-9-]{0,62}\.)*100skins?\."
    r"(?:(?:co|com|net|org|go|game)\.[a-z]{2}|[a-z]{2,63}|xn--[a-z0-9-]{2,59})/"
    r"(?:[a-z]{2}(?:-[a-z]{2})?/)?raffles/"
    r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})"
    r"(?=/?(?:$|[?#\s<>\"'\])}*!,;:]|\.(?!\w)|[^\x00-\x7f]))",
    re.I | re.ASCII,
)


def extract_skins(text):
    found = {}
    for match in SKINS_URL.finditer(text or ''):
        uid = match[1].lower()
        found.setdefault(uid, 'https://' + match[0].split('://')[-1].lower())
    return list(found.items())


def telegram_buttons(message):
    rows = getattr(getattr(message, 'reply_markup', None), 'rows', None) or []
    return ' '.join(getattr(button, 'url', None) or ''
                    for row in rows for button in row.buttons)


class GiveawayQueue:
    def __init__(self, path):
        self.path = path
        self.routing = None
        self.wake = asyncio.Event()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS dogdrop_giveaways(
                id TEXT PRIMARY KEY,url TEXT NOT NULL,message TEXT NOT NULL,
                random_id INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending')""")

    def enqueue(self, text, platform, source, origin=None):
        import feed
        from scanner_stats import record
        # Preserve legacy DogDrop keys. A colon cannot occur in a DogDrop ID.
        entries = [('DogDrop', uid, url) for uid, url in extract(text)]
        entries.extend(('100Skins', '100skins:' + uid, url) for uid, url in extract_skins(text))
        if not entries:
            return 0
        added = 0
        with closing(sqlite3.connect(self.path)) as db, db:
            for site, giveaway_id, url in entries:
                message = feed.raffle(site, url, platform, source, origin)
                inserted = db.execute(
                    'INSERT OR IGNORE INTO dogdrop_giveaways(id,url,message,random_id) VALUES(?,?,?,?)',
                    (giveaway_id, url, message, secrets.randbits(63)),
                ).rowcount
                if not inserted and self.routing and self.routing.journal:
                    self.routing.journal.record(message, '—', 'Дубль')
                added += inserted
                record(db, 'raffle' if inserted else 'repeat', site.lower())
        if added:
            self.wake.set()
        return added

    async def deliver_one(self, send, save):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT id,message,random_id FROM dogdrop_giveaways WHERE state='pending' ORDER BY rowid LIMIT 1"
            ).fetchone()
        if not row:
            return False
        await save()
        route = '100skins' if row[0].startswith('100skins:') else 'dogdrop'
        if self.routing and self.routing.personal_enqueue and not self.routing.group_enabled(route):
            self.routing.personal_enqueue(row[1], {route}, f'giveaway:{route}:{row[0]}')
        else:
            started = asyncio.get_running_loop().time()
            await send(row[1], row[2])
            if self.routing and self.routing.journal:
                self.routing.journal.record(row[1], 'Группа', 'Отправлено', started)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE dogdrop_giveaways SET state='sent' WHERE id=?", (row[0],))
        await save()
        return True

    async def run(self, client, destination, save):
        from telethon.tl.functions.messages import SendMessageRequest
        peer = None

        async def send(message, random_id):
            nonlocal peer
            from feed import parse_queue
            message, entities = parse_queue(message)
            if peer is None:
                peer = await client.get_input_entity(destination)
            try:
                await client(SendMessageRequest(
                    peer=peer, message=message, entities=entities, random_id=random_id, no_webpage=True,
                ))
            except Exception:
                peer = None
                raise

        while True:
            self.wake.clear()
            try:
                if destination and client.is_connected():
                    if await self.deliver_one(send, save):
                        continue
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logging.getLogger('dogdrop-giveaways').warning(
                    'Giveaway delivery retry: %s', type(exc).__name__,
                )
                await asyncio.sleep(5)
