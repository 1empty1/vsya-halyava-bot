"""Opt-in delivery of verified scanner posts from the existing Telegram feed."""
import asyncio
import feed
import delivery_rules as routing
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path

import aiohttp

CATEGORIES = {'betboom': 'BetBoom', 'upgrader': 'Upgrader', 'caser': 'Caser',
              'harrydropper': 'HarryDropper', 'cs2gold': 'CS2Gold', 'dast.skin': 'DAST.SKIN',
              'magicdrop': 'Magic Drop', 'dogdrop': 'DogDrop', '100skins': '100Skins', 'jabka': 'Жабка'}
log = logging.getLogger('halyava')
HD_DEPOSIT = 'harrydropper:verified_deposit'


FEED_HEADER = re.compile(r'^(?:🪄 (MagicDrop) · Промокоды|🎡 (BetBoom) · Колесо фрибетов|🎁 (MagicDrop|DogDrop|HarryDropper|100Skins|Caser|Upgrader) · Розыгрыш)\n')


PAIR = '🎁 Розыгрыши\n'
PROMO_HEADER = re.compile(r'^(?:🐸|🔓|🪄|🎮) (Jabka|MagicDrop|DAST\.SKIN) · (?:Промокоды|Код расшифрован)\n')


def is_scanner_post(text):
    if text.startswith(PAIR) or PROMO_HEADER.match(text):
        return True
    if FEED_HEADER.match(text):
        return True
    return bool(re.search(r'^(?:🎁\s*РОЗЫГРЫШ\s*\||[^\w\n]*\b(?:TELEGRAM|TWITCH|VK)\s*\|)', text))


def classify(text):
    if text.startswith(PAIR):
        return {'upgrader', 'caser'}
    if text.startswith('🎁 РОЗЫГРЫШ | Caser\n'):
        return {'caser'}
    if text.startswith('🎁 РОЗЫГРЫШ | Upgrader\n'):
        return {'upgrader'}
    promo = PROMO_HEADER.match(text)
    if promo:
        return {promo[1].lower()}
    match = FEED_HEADER.match(text)
    if match:
        return {next(v for v in match.groups() if v).lower()}
    # Original quoted text can advertise unrelated sites: classify the scanner header only.
    header = re.split(r'📝\s*Оригинал', text, maxsplit=1)[0]
    result = set()
    for key, pattern in {
        'betboom': r'\bbetboom\b', 'upgrader': r'\bupgrader\b',
        'caser': r'\bcaser\b', 'magicdrop': r'\bMD-[A-Z0-9*?]+|magic[\s.-]*drop',
        'dogdrop': r'\bdogdrop\b',
        'harrydropper': r'\bharrydropper\b',
        'jabka': r'jabka|жабк',
    }.items():
        if re.search(pattern, header, re.I):
            result.add(key)
    return result


class Store:
    def __init__(self, path):
        recipient = os.getenv('HARRY_FREE_USER_ID', '').strip()
        self.harry_free_id = int(recipient) if re.fullmatch('[1-9][0-9]{0,17}', recipient) else None
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS preferences(user_id INTEGER,category TEXT,PRIMARY KEY(user_id,category));
        CREATE TABLE IF NOT EXISTS posts(chat_id INTEGER,message_id INTEGER,PRIMARY KEY(chat_id,message_id));
        CREATE TABLE IF NOT EXISTS deliveries(
          id INTEGER PRIMARY KEY,user_id INTEGER,chat_id INTEGER,message_id INTEGER,
          categories TEXT,state TEXT DEFAULT 'pending',due REAL DEFAULT 0,attempts INTEGER DEFAULT 0,
          UNIQUE(user_id,chat_id,message_id));
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
        ''')

        delivery_columns = {r[1] for r in self.db.execute('PRAGMA table_info(deliveries)')}
        self.db.execute("""CREATE TABLE IF NOT EXISTS deadline_expiry(
            delivery_id INTEGER PRIMARY KEY, expires_at REAL NOT NULL)""")
        if 'variants' not in delivery_columns:
            self.db.execute('ALTER TABLE deliveries ADD COLUMN variants TEXT')
        if 'queued_at' not in delivery_columns:
            self.db.execute('ALTER TABLE deliveries ADD COLUMN queued_at REAL')
        if 'body' not in delivery_columns:
            self.db.execute('ALTER TABLE deliveries ADD COLUMN body TEXT')
        self.db.execute("CREATE INDEX IF NOT EXISTS ready_delivery ON deliveries(id,due) WHERE state='pending'")
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(users)')}
        for name, definition in [('banned','INTEGER NOT NULL DEFAULT 0'),('username',"TEXT NOT NULL DEFAULT ''"),('display_name',"TEXT NOT NULL DEFAULT ''")]:
            if name not in columns:
                self.db.execute(f'ALTER TABLE users ADD COLUMN {name} {definition}')
        self.db.commit()

    def remember_user(self, user):
        self.ensure_user(user['id'])
        name = ' '.join(str(user.get(k) or '') for k in ('first_name','last_name')).strip()
        with self.db:
            self.db.execute('UPDATE users SET username=?,display_name=? WHERE id=?', (user.get('username') or '',name,user['id']))

    def is_banned(self, user_id):
        row = self.db.execute('SELECT banned FROM users WHERE id=?', (user_id,)).fetchone()
        return bool(row and row[0])

    def set_banned(self, user_id, banned):
        self.ensure_user(user_id)
        with self.db:
            self.db.execute('UPDATE users SET banned=? WHERE id=?', (int(banned),user_id))
            if banned:
                self.db.execute('UPDATE users SET active=0 WHERE id=?',(user_id,))
                self.db.execute('DELETE FROM preferences WHERE user_id=?',(user_id,))
                self.db.execute("UPDATE deliveries SET state='cancelled' WHERE user_id=? AND state='pending'",(user_id,))

    def ensure_user(self, user_id):
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO users(id) VALUES(?)', (user_id,))

    def preferences(self, user_id):
        return {r[0] for r in self.db.execute('SELECT category FROM preferences WHERE user_id=?', (user_id,))}

    def toggle(self, user_id, category):
        if self.is_banned(user_id) or category not in CATEGORIES:
            return
        self.ensure_user(user_id)
        with self.db:
            self.db.execute('UPDATE users SET active=1 WHERE id=?', (user_id,))
            if category in self.preferences(user_id):
                self.db.execute('DELETE FROM preferences WHERE user_id=? AND category=?', (user_id, category))
            else:
                self.db.execute('INSERT INTO preferences VALUES(?,?)', (user_id, category))

    def all_on(self, user_id):
        if self.is_banned(user_id):
            return
        self.ensure_user(user_id)
        with self.db:
            self.db.execute('UPDATE users SET active=1 WHERE id=?', (user_id,))
            self.db.executemany('INSERT OR IGNORE INTO preferences VALUES(?,?)', [(user_id, k) for k in CATEGORIES])

    def stop(self, user_id):
        with self.db:
            self.db.execute('UPDATE users SET active=0 WHERE id=?', (user_id,))
            self.db.execute('DELETE FROM preferences WHERE user_id=?', (user_id,))
            self.db.execute("UPDATE deliveries SET state='cancelled' WHERE user_id=? AND state='pending'", (user_id,))

    def enqueue(self, chat_id, message_id, categories, variants=None, *, text=''):
        # HarryDropper and CS2Gold are dispatched directly with verified metadata.
        if not categories or {'harrydropper', 'cs2gold'} & set(categories):
            return 0
        # A scanner-generated text promo already has its own durable delivery.
        # Unmatched group messages (including photo captions) still use copyMessage.
        key = feed.magic_delivery_key(text) if 'magicdrop' in categories else None
        if key and self.db.execute('SELECT 1 FROM posts WHERE chat_id=? AND message_id=?',
                                   self.generated_ids(key)).fetchone():
            with self.db:
                self.db.execute('INSERT OR IGNORE INTO posts VALUES(?,?)', (chat_id, message_id))
            log.info('MagicDrop group echo matched post=%s', message_id)
            return 0
        rules = {routing.rule_for(key, text) for key in categories if key in CATEGORIES}
        return self._queue(chat_id, message_id, rules, variants=variants)

    def enqueue_deadline(self, event_key, body, expires_at):
        """Private owner channel, independent of all ordinary subscription rules."""
        uid = self.harry_free_id
        if not uid or expires_at <= time.time():
            return False
        chat_id, message_id = self.generated_ids(event_key)
        with self.db:
            if not self.db.execute('SELECT 1 FROM users WHERE id=? AND active=1 AND banned=0', (uid,)).fetchone():
                return False
            if not self.db.execute('INSERT OR IGNORE INTO posts VALUES(?,?)', (chat_id, message_id)).rowcount:
                return True
            delivery = self.db.execute("""INSERT INTO deliveries(user_id,chat_id,message_id,categories,body,queued_at)
                                         VALUES(?,?,?,'["deadline"]',?,?)""",
                                       (uid, chat_id, message_id, body, time.time()))
            self.db.execute('INSERT INTO deadline_expiry VALUES(?,?)', (delivery.lastrowid, expires_at))
        return True

    def enqueue_generated(self, event_key, body, categories, *, harry_deposit=False, harry_rule=None):
        if not body or not categories:
            return 0
        rules = {routing.rule_for(key, body) for key in categories if key in CATEGORIES}
        if 'harrydropper' in rules:
            if rules != {'harrydropper'}:
                raise ValueError('HarryDropper must be delivered separately')
            key = harry_rule or ('harry_deposit' if harry_deposit is True else 'harry_unknown')
            if key not in routing.HARRY:
                raise ValueError('Unknown HarryDropper rule')
            rules = {key}
        return self._queue(*self.generated_ids(event_key), rules, body=body)

    @staticmethod
    def generated_ids(event_key):
        digest = hashlib.sha256(str(event_key).encode('utf-8')).hexdigest()
        chat_id = -10**15 - (int(digest[:12], 16) & ((1 << 50) - 1))
        message_id = int(digest[12:28], 16) & ((1 << 62) - 1)
        return chat_id, message_id

    def _queue(self, chat_id, message_id, rules, *, body=None, variants=None):
        if not rules:
            return 0
        with self.db:
            new = self.db.execute('INSERT OR IGNORE INTO posts VALUES(?,?)', (chat_id, message_id)).rowcount
            if not new:
                return 0
            queries, params = [], []
            for key in sorted(rules):
                flags = routing.audience(self, key)
                if flags['owner'] and not self.harry_free_id:
                    raise RuntimeError('Missing HarryDropper private recipient')
                if not flags['owner'] and not flags['subscribers']:
                    continue
                queries.append("""
                    SELECT u.id, ? AS rule FROM users u
                    LEFT JOIN preferences p ON p.user_id=u.id AND p.category=?
                    WHERE u.id>0 AND u.active=1 AND u.banned=0
                    AND ((? AND p.user_id IS NOT NULL) OR (u.id=? AND (? OR p.user_id IS NOT NULL)))
                """)
                params.extend((key, routing.category(key), flags['subscribers'],
                               self.harry_free_id if flags['owner'] else None,
                               not routing.legacy_owner(self, key)))
            if not queries:
                return 0
            # Save only matching rules per user so later edits cannot expand a combined post.
            return self.db.execute(f"""
                INSERT OR IGNORE INTO deliveries(user_id,chat_id,message_id,categories,body,variants,queued_at)
                SELECT id,?,?,json_group_array(rule),?,?,? FROM ({" UNION ALL ".join(queries)})
                GROUP BY id ORDER BY id
            """, (chat_id, message_id, body, json.dumps(variants, ensure_ascii=False) if variants else None,
                  time.time(), *params)).rowcount

    def pending(self, *, prioritize_magic=False):
        order = "categories='[\"magicdrop\"]' DESC, id" if prioritize_magic else "id"
        return self.db.execute(f"SELECT * FROM deliveries WHERE state='pending' AND due<=? ORDER BY {order} LIMIT 50",
                               (time.time(),)).fetchall()

    def wanted_categories(self, row):
        uid = row['user_id']
        if not self.db.execute('SELECT 1 FROM users WHERE id=? AND id>0 AND active=1 AND banned=0',
                               (uid,)).fetchone():
            return set()
        keys = set(json.loads(row['categories']))
        if keys == {'deadline'}:
            settings = json.loads(self.get('panel:settings', '{}')).get('deadlines', {})
            unexpired = self.db.execute('SELECT 1 FROM deadline_expiry WHERE delivery_id=? AND expires_at>?',
                                        (row['id'], time.time())).fetchone()
            if uid == self.harry_free_id and unexpired and settings.get('enabled', True):
                return keys
            return set()
        prefs = self.preferences(uid)
        if 'harrydropper' in keys:
            # Legacy unverified rows must never fan out, even after editing the new rules.
            if HD_DEPOSIT not in keys and (uid != self.harry_free_id or 'harrydropper' not in prefs):
                return set()
            keys = {'harry_deposit' if HD_DEPOSIT in keys else 'harry_unknown'}
        allowed = set()
        for key in keys & routing.RULES:
            flags = routing.audience(self, key)
            cat = routing.category(key)
            if (flags['subscribers'] and cat in prefs or
                    flags['owner'] and uid == self.harry_free_id and
                    (cat in prefs or not routing.legacy_owner(self, key))):
                allowed.add(cat)
        return allowed

    def still_wanted(self, row):
        return bool(self.wanted_categories(row))

    def finish(self, row_id, state):
        with self.db:
            self.db.execute('UPDATE deliveries SET state=? WHERE id=?', (state, row_id))

    def retry(self, row_id, seconds):
        with self.db:
            self.db.execute('UPDATE deliveries SET due=?,attempts=attempts+1 WHERE id=?', (time.time()+seconds, row_id))

    def get(self, key, default='0'):
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, str(value)))


class APIError(Exception):
    def __init__(self, data):
        self.code = data.get('error_code', 0)
        self.retry_after = data.get('parameters', {}).get('retry_after', 0)
        self.description = data.get('description', '')
        super().__init__('Telegram API error ' + str(self.code))


class Bot:
    def __init__(self, token, store, source_chat, senders):
        self.token, self.store, self.source_chat, self.senders = token, store, source_chat, set(senders)
        self.session = None
        self.admin = None
        self.delivery_ready = asyncio.Event()

    async def api(self, method, **payload):
        async with self.session.post('https://api.telegram.org/bot'+self.token+'/'+method, json=payload) as response:
            data = await response.json()
        if not data.get('ok'):
            raise APIError(data)
        return data['result']

    def keyboard(self, user_id):
        chosen = self.store.preferences(user_id)
        rows = [[{'text': ('✅ ' if k in chosen else '▫️ ')+name, 'callback_data': 'toggle:'+k}] for k, name in CATEGORIES.items()]
        rows += [[{'text': '✅ Включить всё', 'callback_data': 'all'}, {'text': '🔕 Отключить всё', 'callback_data': 'stop'}]]
        if self.admin and user_id in self.admin.owners:
            rows.append([{'text':'🎛 Центр управления','callback_data':'adm:home'}])
        return {'inline_keyboard': rows}

    async def menu(self, user_id, message_id=None):
        self.store.ensure_user(user_id)
        if self.store.is_banned(user_id):
            await self.api('sendMessage',chat_id=user_id,text='Доступ к рассылке ограничен администратором.')
            return
        chosen = self.store.preferences(user_id)
        text = ('🎁 Вся халява\n\nВыбери категории для личной рассылки кнопками ниже.\n'
                'Публикация в общей группе управляется администратором.\n\n'
                'Включено: '+(', '.join(v for k, v in CATEGORIES.items() if k in chosen) or 'ничего')+
                '\n\nПриходят только новые публикации после включения категории.\n'
                '/menu — изменить выбор · /stop — отключить рассылку')
        if self.admin and user_id in self.admin.owners:
            text += '\n\n🛠 /admin — управление сканером'
        payload = dict(chat_id=user_id, text=text, reply_markup=self.keyboard(user_id))
        if message_id:
            try:
                await self.api('editMessageText', message_id=message_id, **payload)
            except APIError as exc:
                if exc.code == 400 and 'not modified' in exc.description.lower():
                    return
                raise
        else:
            await self.api('sendMessage', **payload)

    async def update(self, update):
        cb = update.get('callback_query')
        if cb:
            if self.admin and await self.admin.callback(cb):
                return
            user_id = cb['from']['id']
            message = cb.get('message', {})
            if message.get('chat', {}).get('id') != user_id or message.get('chat', {}).get('type') != 'private':
                return
            self.store.remember_user(cb['from'])
            if self.store.is_banned(user_id):
                await self.api('answerCallbackQuery', callback_query_id=cb['id'], text='Доступ к рассылке ограничен администратором.', show_alert=True)
                return
            # Persist the callback ID alongside preference changes to make replays safe.
            if self.store.get('callback', '') != cb['id']:
                action = cb.get('data', '')
                if action.startswith('toggle:'):
                    self.store.toggle(user_id, action[7:])
                elif action == 'all':
                    self.store.all_on(user_id)
                elif action == 'stop':
                    self.store.stop(user_id)
                self.store.set('callback', cb['id'])
            try:
                await self.api('answerCallbackQuery', callback_query_id=cb['id'])
            except APIError:
                pass
            await self.menu(user_id, message.get('message_id'))
            return
        message = next((update[k] for k in ('message', 'channel_post', 'edited_message', 'edited_channel_post') if k in update), None)
        if not message:
            return
        chat = message['chat']
        text = message.get('text') or message.get('caption') or ''
        if chat['type'] == 'private':
            sender = message.get('from', {})
            if sender.get('id') == chat['id']:
                self.store.remember_user(sender)
            if self.store.is_banned(chat['id']):
                await self.api('sendMessage',chat_id=chat['id'],text='Доступ к рассылке ограничен администратором.')
                return
            if self.admin and await self.admin.handle(message):
                return
            cmd = text.split(maxsplit=1)[0].split('@')[0] if text else ''
            if cmd == '/stop':
                self.store.stop(chat['id'])
                await self.api('sendMessage', chat_id=chat['id'], text='🔕 Личная рассылка отключена. /menu — выбрать категории заново.')
            elif cmd in ('/start', '/menu', '/help'):
                await self.menu(chat['id'])
            return
        if chat['id'] != self.source_chat:
            return
        # Source is a discussion group: never distribute ordinary participant messages.
        if message.get('from', {}).get('id') not in self.senders or not is_scanner_post(text):
            return
        variants = None
        if text.startswith(PAIR):
            try:
                variants = feed.personal_raffles(message)
            except (KeyError, TypeError, ValueError):
                log.warning('Incomplete raffle links in group message %s', message['message_id'])
                return
        if self.store.enqueue(chat['id'], message['message_id'], classify(text), variants, text=text):
            self.delivery_ready.set()

    async def wait_for_delivery(self, timeout):
        # Clear before the synchronous queue check, so arrivals cannot be lost.
        self.delivery_ready.clear()
        rows = self.store.pending()
        if rows:
            return rows
        try:
            await asyncio.wait_for(self.delivery_ready.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self.store.pending()

    async def send_delivery(self, row):
        if row['body']:
            return await self.api('sendMessage', chat_id=row['user_id'], text=row['body'],
                                  parse_mode='HTML', link_preview_options={'is_disabled': True})
        if row['variants']:
            variants = json.loads(row['variants'])
            chosen = self.store.wanted_categories(row) & variants.keys()
            if not chosen:
                return
            if len(chosen) == 1:
                return await self.api('sendMessage', chat_id=row['user_id'], text=variants[next(iter(chosen))],
                                      parse_mode='HTML', link_preview_options={'is_disabled': True})
        return await self.api('copyMessage', chat_id=row['user_id'], from_chat_id=row['chat_id'], message_id=row['message_id'])

    async def deliveries(self):
        while True:
            for row in await self.wait_for_delivery(1):
                if not self.store.still_wanted(row):
                    self.store.finish(row['id'], 'cancelled')
                    continue
                try:
                    await self.send_delivery(row)
                    self.store.finish(row['id'], 'sent')
                except APIError as exc:
                    if exc.code == 403:
                        self.store.stop(row['user_id'])
                    elif exc.code == 429:
                        self.store.retry(row['id'], exc.retry_after or 30)
                        await asyncio.sleep(exc.retry_after or 30)
                    elif exc.code == 400:
                        self.store.finish(row['id'], 'failed')
                        log.warning('A source message cannot be copied; delivery marked failed')
                    else:
                        self.store.retry(row['id'], min(300, 2**min(row['attempts']+1, 8)))
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    self.store.retry(row['id'], 15)
                await asyncio.sleep(.1)

    async def run(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session:
            self.session = session
            me = await self.api('getMe')
            if me['username'].lower() != os.getenv('EXPECTED_BOT_USERNAME', 'vsyaHalyava_bot').lower():
                raise RuntimeError('Unexpected bot identity')
            webhook = await self.api('getWebhookInfo')
            if webhook.get('url'):
                raise RuntimeError('Existing webhook detected: refusing to replace it automatically')
            log.info('Bot @%s is running', me['username'])
            sender = asyncio.create_task(self.deliveries())
            try:
                while True:
                    if sender.done():
                        sender.result()
                    try:
                        updates = await self.api('getUpdates', offset=int(self.store.get('offset')), timeout=25,
                                                 allowed_updates=['message', 'channel_post', 'edited_message', 'edited_channel_post', 'callback_query'])
                        for update in updates:
                            await self.update(update)
                            self.store.set('offset', update['update_id']+1)
                    except APIError as exc:
                        if exc.code in (401, 409):
                            raise RuntimeError('Token rejected or another bot instance is polling') from None
                        log.warning('Telegram temporary error %s', exc.code)
                        await asyncio.sleep(exc.retry_after or 5)
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        log.warning('Telegram connection interrupted; retrying')
                        await asyncio.sleep(5)
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    token = os.environ['BOT_TOKEN'].strip()
    source = int(os.environ['SOURCE_CHAT_ID'])
    senders = [int(x.strip()) for x in os.environ['SCANNER_SENDER_IDS'].split(',')]
    store = Store(os.getenv('DATA_PATH', './data/bot.sqlite3'))
    try:
        asyncio.run(Bot(token, store, source, senders).run())
    finally:
        store.db.close()


if __name__ == '__main__':
    main()
