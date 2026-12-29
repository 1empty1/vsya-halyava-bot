"""Permanent cross-platform giveaway deduplication and retryable delivery."""
import asyncio
import logging
import re
import secrets
import sqlite3
from contextlib import closing

PATTERN = re.compile(r'''(?<![\w./@-])(?:https?://)?(?:www\.)?magic-drop\.win/giveaway/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_-]+)(?=$|[\s/?#<>"'\])}.,!:;*])''', re.I)

def extract(text):
    found = {}
    for match in PATTERN.finditer(text or ''):
        key = match.group(1) + '/' + match.group(2)
        found.setdefault(key, 'https://magic-drop.win/giveaway/' + key)
    return list(found.items())

class GiveawayQueue:
    def __init__(self, path):
        self.path = path
        self.routing = None
        self.wake = asyncio.Event()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS magic_giveaways(key TEXT PRIMARY KEY,url TEXT NOT NULL,message TEXT NOT NULL,random_id INTEGER NOT NULL,state TEXT NOT NULL DEFAULT \'pending\')')

    def enqueue(self, text, platform, source, origin=None):
        import feed
        from scanner_stats import record
        added = 0
        with closing(sqlite3.connect(self.path)) as db, db:
            for key, url in extract(text):
                message = feed.raffle('MagicDrop', url, platform, source, origin)
                inserted = db.execute('INSERT OR IGNORE INTO magic_giveaways(key,url,message,random_id) VALUES(?,?,?,?)', (key,url,message,secrets.randbits(63))).rowcount
                if not inserted and self.routing and self.routing.journal:
                    self.routing.journal.record(message, '—', 'Дубль')
                added += inserted
                record(db, 'raffle' if inserted else 'repeat', 'magic')
        if added:
            self.wake.set()
        return added

    async def deliver_one(self, send, save):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT key,message,random_id FROM magic_giveaways WHERE state='pending' ORDER BY rowid LIMIT 1").fetchone()
        if not row:
            return False
        # Persist the intent and stable Telegram random_id before attempting delivery.
        await save()
        route = 'magic_raffle'
        if self.routing and self.routing.personal_enqueue and not self.routing.group_enabled(route):
            self.routing.personal_enqueue(row[1], {'magicdrop'}, f'giveaway:{route}:{row[0]}')
        else:
            started = asyncio.get_running_loop().time()
            await send(row[1], row[2])
            if self.routing and self.routing.journal:
                self.routing.journal.record(row[1], 'Группа', 'Отправлено', started)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE magic_giveaways SET state='sent' WHERE key=?", (row[0],))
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
                await client(SendMessageRequest(peer=peer,message=message, entities=entities,random_id=random_id,no_webpage=True))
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
                logging.getLogger('magic-giveaways').warning('Giveaway delivery retry: %s',type(exc).__name__)
                await asyncio.sleep(5)
