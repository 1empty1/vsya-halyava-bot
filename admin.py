"""Private owner-only scanner management with durable, idempotent jobs."""
import dashboard
import monitor_panel
import asyncio
import json
import secrets
import logging
import re
import time
from urllib.parse import urlparse
from telethon import errors
from telethon.tl.functions.channels import JoinChannelRequest

log = logging.getLogger('admin')
HELP = """🛠 Управление сканером

/status — состояние и очередь
/addtg @username — добавить публичный Telegram-канал
/addtwitch login — добавить Twitch-канал
/deltg @username — убрать Telegram-канал из сканирования
/deltwitch login — убрать Twitch-канал
/channels tg 1 — список Telegram, страница 1
/channels twitch 1 — список Twitch

Можно указывать ссылки t.me/username и twitch.tv/login.
Telegram: сканер подписывается своим аккаунтом. При удалении перестаёт читать источник, но остаётся подписанным.
Twitch: изменения применяются при следующем выборе чатов (обычно до 7 минут), с лимитом сканера 90.
/jobs — последние операции и результат
/admin — эта справка"""
COMMANDS = {'/admin', '/status', '/channels', '/jobs', '/addtg', '/addtwitch', '/deltg', '/deltwitch'}

def normalize_channel(value, platform):
    value = value.strip()
    if platform == 'TELEGRAM' and re.fullmatch(r'-100\d{5,}', value):
        return value
    if '/' in value or '://' in value:
        parsed = urlparse(value if '://' in value else 'https://' + value)
        hosts = {'t.me', 'telegram.me'} if platform == 'TELEGRAM' else {'twitch.tv', 'www.twitch.tv'}
        if parsed.scheme != 'https' or parsed.netloc.lower() not in hosts or parsed.query or parsed.fragment:
            raise ValueError('Нужна ссылка на канал: t.me/username или twitch.tv/login.')
        value = parsed.path.strip('/')
    else:
        value = value.lstrip('@' if platform == 'TELEGRAM' else '#@')
    if not re.fullmatch(r'[A-Za-z0-9_]{1,32}' if platform == 'TELEGRAM' else r'[A-Za-z0-9_]{1,25}', value):
        raise ValueError('Укажи публичный username канала или ID чата в формате -1001234567890.')
    return value.lower()

def migrate_channel_duplicates(db):
    """Keep the oldest source row; retain removed rows for recovery."""
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS channel_duplicates_backup(id INTEGER PRIMARY KEY,name TEXT,platform TEXT)')
        duplicates = db.execute('SELECT id,name,platform FROM channels WHERE id NOT IN (SELECT min(id) FROM channels GROUP BY platform,lower(trim(name)))').fetchall()
        db.executemany('INSERT OR IGNORE INTO channel_duplicates_backup(id,name,platform) VALUES(?,?,?)', [tuple(r) for r in duplicates])
        db.executemany('DELETE FROM channels WHERE id=?', [(r[0],) for r in duplicates])
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS channels_unique_name ON channels(platform,lower(trim(name)))')
    return len(duplicates)

def channel_exists(db, name, platform):
    for record in db.execute('SELECT name FROM channels WHERE platform=?', (platform,)):
        try:
            if normalize_channel(record[0], platform) == name:
                return True
        except ValueError:
            continue
    return False

class Admin:
    def __init__(self, bot, app, owners):
        self.bot, self.app, self.owners = bot, app, set(owners)
        self.db = bot.store.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS admin_jobs(
            id INTEGER PRIMARY KEY, chat_id INTEGER, message_id INTEGER, action TEXT,
            platform TEXT, name TEXT, state TEXT DEFAULT 'pending', result TEXT DEFAULT '',
            due REAL DEFAULT 0, UNIQUE(chat_id,message_id))""")
        if 'sites' not in {r[1] for r in self.db.execute('PRAGMA table_info(admin_jobs)')}:
            self.db.execute('ALTER TABLE admin_jobs ADD COLUMN sites TEXT')
        self.db.commit()

    def jobs(self):
        return self.db.execute('SELECT * FROM admin_jobs ORDER BY id').fetchall()

    def signal(self):
        if 'persist_event' in self.app:
            self.app['persist_event'].set()

    def ui_state(self, owner):
        return json.loads(self.bot.store.get(f'admin_ui:{owner}', '{}'))

    def set_ui(self, owner, value):
        self.bot.store.set(f'admin_ui:{owner}', json.dumps(value))
        self.signal()

    @staticmethod
    def button(text, data):
        return {'text': text, 'callback_data': 'adm:' + data}

    async def show(self, owner, text, rows, message_id=None, *, rich=False):
        from bot import APIError
        payload = dict(chat_id=owner, text=text, reply_markup={'inline_keyboard':rows})
        if rich:
            payload.update(parse_mode='HTML', link_preview_options={'is_disabled': True})
        if message_id:
            try:
                await self.bot.api('editMessageText', message_id=message_id, **payload)
                return
            except APIError as exc:
                if 'not modified' in exc.description.lower():
                    return
                if exc.code != 400:
                    raise
        await self.bot.api('sendMessage', **payload)

    async def home(self, owner, message_id=None):
        self.set_ui(owner, {})
        await self.panel(owner, 'home', message_id)

    async def panel(self, owner, screen, mid, brand=None, page=0):
        text, rows = dashboard.render(self, owner, screen, brand, page)
        if screen == 'home':
            from panel_api import panel_url
            url = panel_url()
            if url:
                rows = [[{'text': '🎛 Открыть панель', 'web_app': {'url': url}, 'style': 'primary'}],
                        [self.button('🔎 Поиск', 'find'), self.button('📬 Доставка', 'delivery')],
                        [self.button('🩺 Диагностика', 'diag'), self.button('☰ Все команды', 'classic')],
                        [self.button('↻ Обновить', 'home')]]
        await self.show(owner, text, rows, mid, rich=True)

    async def listing(self, owner, kind, page, message_id=None):
        b=self.button
        scanner=self.app.get('scanner_store')
        platform={'tg':'TELEGRAM','tw':'TWITCH'}[kind]
        if not scanner:
            return await self.show(owner,'Сканер ещё запускается.',[[b('← Главное меню','home')]],message_id)
        rows=scanner.db.execute('SELECT min(id) AS id,name FROM channels WHERE platform=? GROUP BY name ORDER BY name COLLATE NOCASE',(platform,)).fetchall()
        pages=max(1,(len(rows)+9)//10);page=max(0,min(page,pages-1))
        buttons=[[b('➕ Добавить канал',f'add:{kind}'), b('🔍 Поиск','find')]]
        for row in rows[page*10:page*10+10]:
            buttons.append([b('📺 '+row['name'],f"pick:{kind}:{row['id']}:{page}")])
        nav=[]
        if page: nav.append(b('← Назад',f'list:{kind}:{page-1}'))
        nav.append(b(f'{page+1} / {pages}',f'list:{kind}:{page}'))
        if page+1<pages: nav.append(b('Вперёд →',f'list:{kind}:{page+1}'))
        buttons.extend([nav,[b('‹ Источники','sources'),b('⌂ Меню','home')]])
        await self.show(owner,f"{'✈️ Telegram' if kind=='tg' else '🟣 Twitch'} · {len(rows)} источников\nСтраница {page+1} / {pages}\n\nНажми на канал, чтобы убрать его из сканирования.",buttons,message_id)

    async def users_page(self, owner, page, mid=None):
        b=self.button
        total=self.db.execute('SELECT count(*) FROM users').fetchone()[0]
        banned=self.db.execute('SELECT count(*) FROM users WHERE banned=1').fetchone()[0]
        pages=max(1,(total+9)//10);page=max(0,min(page,pages-1))
        rows=self.db.execute('SELECT * FROM users ORDER BY id LIMIT 10 OFFSET ?', (page*10,)).fetchall()
        buttons=[]
        for row in rows:
            label=('@'+row['username']) if row['username'] else (row['display_name'] or str(row['id']))
            buttons.append([b(('🚫 ' if row['banned'] else '👤 ')+label[:40],f"user:{row['id']}:{page}")])
        nav=[]
        if page:nav.append(b('← Назад',f'users:{page-1}'))
        nav.append(b(f'{page+1} / {pages}',f'users:{page}'))
        if page+1<pages:nav.append(b('Вперёд →',f'users:{page+1}'))
        buttons.extend([nav,[b('🔍 Поиск','find'),b('📊 Подписки','audience')],[b('⌂ Главное меню','home')]])
        await self.show(owner,f'👥 Пользователи бота: {total} · Забанены: {banned}\nСтраница {page+1} / {pages}\n\nВыбери пользователя. Имена старых пользователей появятся после их следующего обращения к боту.',buttons,mid)

    async def user_card(self, owner, uid, page, mid=None):
        from bot import CATEGORIES
        b=self.button;row=self.db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        if row is None:return await self.users_page(owner,page,mid)
        chosen=self.bot.store.preferences(uid)
        names=', '.join(v for k,v in CATEGORIES.items() if k in chosen) or 'нет'
        text=f"👤 {row['display_name'] or 'Имя пока неизвестно'}\nID: {uid}\n"+('@'+row['username']+'\n' if row['username'] else '')+f"Статус: {'🚫 Забанен' if row['banned'] else 'Доступ разрешён'}\nПодписки: {names}"
        buttons=[]
        if uid not in self.owners:
            buttons.append([b('✅ Разбанить' if row['banned'] else '🚫 Забанить',f"{'unban' if row['banned'] else 'ban'}:{uid}:{page}")])
        else:text+='\n🛡 Администратор — бан недоступен.'
        buttons.append([b('← Пользователи',f'users:{page}'),b('⌂ Меню','home')])
        await self.show(owner,text,buttons,mid)

    def monitor_db(self):
        scanner = self.app.get('scanner_store')
        return scanner.db if scanner else None

    def request_checkpoint(self):
        request = self.app.get('request_scanner_save')
        if request:
            request()

    async def wheels(self, owner, mid, mode, page, selected=None):
        report = self.app.get('scanner_status', {}).get('referrals', {})
        text, rows = monitor_panel.wheel_view(self.monitor_db(), report, self.button, mode, page, selected)
        await self.show(owner, text, rows, mid, rich=True)

    async def callback(self, cb):
        data=cb.get('data','')
        if not data.startswith('adm:'):return False
        owner=cb.get('from',{}).get('id');message=cb.get('message',{});chat=message.get('chat',{})
        from bot import APIError
        allowed=owner in self.owners and chat.get('id')==owner and chat.get('type')=='private'
        try:
            await self.bot.api('answerCallbackQuery', callback_query_id=cb['id'], **({} if allowed else {'text':'Нет доступа','show_alert':True}))
        except APIError:pass
        if not allowed:return True
        mid=message.get('message_id');parts=data.split(':');action=parts[1];b=self.button
        if action=='banconfirm':
            state=self.ui_state(owner)
            if state.get('mode')!='ban' or state.get('token')!=parts[-1] or state.get('uid') in self.owners:
                await self.show(owner,'Подтверждение устарело.',[[b('👥 Пользователи','users:0')]],mid)
                return True
            uid=state['uid'];page=state['page']
            self.bot.store.set_banned(uid,state['banned'])
            self.set_ui(owner,{})
            await self.user_card(owner,uid,page,mid)
            return True
        if action=='confirm':
            state=self.ui_state(owner)
            if state.get('mode')!='delete' or state.get('token')!=parts[-1]:
                await self.show(owner,'Эта кнопка уже использована или устарела.',[[b('⌂ Главное меню','home')]],mid)
                return True
            with self.db:
                # Negative IDs reserve a separate idempotency namespace for button operations.
                self.db.execute('INSERT OR IGNORE INTO admin_jobs(chat_id,message_id,action,platform,name) VALUES(?,?,?,?,?)',
                    (owner,-int(state['token'],16),'delete',state['platform'],state['name']))
                self.db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(f'admin_ui:{owner}','{}'))
            self.signal()
            await self.show(owner,'⏳ Удаление принято. Сообщу результат после сохранения.',[[b('📋 К списку',f"list:{state['kind']}:{state['page']}"),b('🕘 Операции','jobs')]],mid)
            return True
        if action == 'group' and len(parts) == 3 and parts[2] in {'betboom', 'upgrader', 'caser'}:
            key = f'group_delivery:{parts[2]}'
            enabled = self.bot.store.get(key, '0') == '1'
            self.bot.store.set(key, '0' if enabled else '1')
            if parts[2] == 'caser':
                self.bot.store.set('group_delivery:caser_wheel', '0' if enabled else '1')
            self.signal()
            await self.panel(owner, 'settings', mid)
            return True
        self.set_ui(owner,{})
        if action in ('find', 'caseradd'):
            self.set_ui(owner, {'mode': action, 'expires': time.time()+300})
            prompt = ('🔍 Введи логин пользователя, его ID, имя канала или профиль Caser.'
                      if action == 'find' else '🎡 Пришли ссылку на Caser. Например, https://raffles.caser.new/theeto')
            await self.show(owner, prompt, [[b('Отмена','home')]], mid)
        elif re.fullmatch(r'adm:wheels:(all|active|paused|errors):[0-9]{1,5}', data):
            await self.wheels(owner, mid, parts[2], int(parts[3]))
        elif re.fullmatch(r'adm:wheel:[0-9]{1,15}:(all|active|paused|errors):[0-9]{1,5}', data):
            await self.wheels(owner, mid, parts[3], int(parts[4]), int(parts[2]))
        elif re.fullmatch(r'adm:wheelset:[0-9]{1,15}:[01]', data):
            db = self.monitor_db()
            if monitor_panel.available(db):
                with db:
                    db.execute("UPDATE referral_targets SET enabled=? WHERE id=? AND site='caser' AND kind='wheel'",
                               (int(parts[3]), int(parts[2])))
                self.request_checkpoint()
            await self.wheels(owner, mid, 'all', 0, int(parts[2]))
        elif re.fullmatch(r'adm:failures:[0-9]{1,5}', data):
            answer, rows = monitor_panel.failures(self.monitor_db(), b, int(parts[2]))
            await self.show(owner, answer, rows, mid, rich=True)
        elif action == 'classic':
            text, rows = dashboard.render(self, owner, 'home')
            await self.show(owner, text, rows, mid, rich=True)
        elif action in dashboard.SCREENS:
            await self.panel(owner,action,mid)
        elif action=='brand' and len(parts)==4 and parts[2] in dashboard.GROUPS and re.fullmatch(r'[0-9]{1,4}',parts[3]):
            await self.panel(owner,'partners',mid,parts[2],int(parts[3]))
        elif action=='view' and len(parts)==3 and parts[2] in ('0','1'):
            self.bot.store.set(f'compact:{owner}',parts[2])
            self.signal()
            await self.panel(owner,'home',mid)
        elif action=='users' and len(parts)==3 and parts[2].isdigit():
            await self.users_page(owner,int(parts[2]),mid)
        elif action in ('user','ban','unban') and len(parts)==4 and parts[2].isdigit() and parts[3].isdigit():
            uid=int(parts[2]);page=int(parts[3])
            if action=='user' or uid in self.owners:
                await self.user_card(owner,uid,page,mid)
            elif self.db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
                token=secrets.token_hex(6)
                self.set_ui(owner,{'mode':'ban','token':token,'uid':uid,'page':page,'banned':action=='ban'})
                text=(f'Забанить пользователя {uid}?\nЛичная рассылка будет отключена, ожидающие отправки отменены.' if action=='ban' else f'Разбанить пользователя {uid}?\nПосле разбана он сам сможет выбрать подписки заново.')
                await self.show(owner,text,[[b('Подтвердить','banconfirm:'+token)],[b('Отмена',f'user:{uid}:{page}')]],mid)
            else:await self.users_page(owner,page,mid)
        elif action=='subscriptions':await self.bot.menu(owner,mid)
        elif action=='list' and len(parts)==4 and parts[2] in ('tg','tw') and parts[3].isdigit():
            await self.listing(owner,parts[2],int(parts[3]),mid)
        elif action=='add' and len(parts)==3 and parts[2] in ('tg','tw'):
            kind=parts[2];self.set_ui(owner,{'mode':'add','kind':kind,'expires':time.time()+900})
            await self.show(owner,('✈️ Новый Telegram-источник' if kind=='tg' else '🟣 Новый Twitch-канал')+'\n\nПришли следующим сообщением ссылку, @username или ID чата.\n'+('Для публичного канала укажи @username или t.me/username. Для группы укажи ID в формате -1001234567890. Аккаунт сканера уже должен состоять в группе.' if kind=='tg' else 'Канал включится при следующем выборе чатов, обычно до 7 минут.'),[[b('Отмена','home')]],mid)
        elif action=='pick' and len(parts)==5 and parts[2] in ('tg','tw') and parts[3].isdigit() and parts[4].isdigit():
            kind=parts[2];platform={'tg':'TELEGRAM','tw':'TWITCH'}[kind];scanner=self.app.get('scanner_store')
            row=scanner.db.execute('SELECT name FROM channels WHERE id=? AND platform=?',(int(parts[3]),platform)).fetchone() if scanner else None
            if not row:
                await self.listing(owner,kind,int(parts[4]),mid)
                return True
            try:name=normalize_channel(row['name'],platform)
            except ValueError:
                await self.show(owner,'У этого старого источника нестандартный адрес. Удаление кнопкой пока недоступно.',[[b('← Назад',f'list:{kind}:{parts[4]}')]],mid)
                return True
            token=secrets.token_hex(6)
            self.set_ui(owner,{'mode':'delete','token':token,'name':name,'platform':platform,'kind':kind,'page':int(parts[4])})
            await self.show(owner,f'Убрать {name} из сканирования?\n\n'+('Аккаунт останется подписан на Telegram-канал.' if kind=='tg' else 'Изменение применится при следующем выборе чатов.'),[[b('🗑 Да, убрать','confirm:'+token)],[b('← Отмена',f'list:{kind}:{parts[4]}')]],mid)
        elif action in ('status','jobs'):
            await self.handle({'from':{'id':owner},'chat':chat,'message_id':mid,'text':'/'+action}, panel_id=mid)
        else:await self.home(owner,mid)
        return True

    async def handle(self, message, panel_id=None):
        text = message.get('text') or ''
        parts = text.split()
        cmd = parts[0].split('@')[0].lower() if parts else ''
        chat = message.get('chat', {})
        sender = message.get('from', {}).get('id')
        if chat.get('type') != 'private' or sender not in self.owners or chat.get('id') != sender:
            return cmd in COMMANDS
        state=self.ui_state(sender)
        if cmd == '/admin':
            await self.home(sender, panel_id)
            return True
        if cmd not in COMMANDS:
            if text.startswith('/'):
                self.set_ui(sender,{})
                return False
            if state.get('mode') in ('find', 'caseradd'):
                self.set_ui(sender, {})
                if state.get('expires', 0) < time.time():
                    await self.home(sender)
                    return True
                if state['mode'] == 'find':
                    answer, rows = monitor_panel.search(self, self.monitor_db(), text)
                else:
                    answer = monitor_panel.add_profile(self.monitor_db(), text.strip())
                    self.request_checkpoint()
                    rows = [[self.button('＋ Ещё профиль', 'caseradd'), self.button('🎡 Колёса', 'wheels:all:0')],
                            [self.button('⌂ Меню', 'home')]]
                await self.show(sender, answer, rows)
                return True
            if state.get('mode')!='add':return False
            if state.get('expires',0)<time.time():
                await self.home(sender)
                return True
            cmd='/addtg' if state['kind']=='tg' else '/addtwitch'
            parts=[cmd,text.strip()]
        reply = HELP
        if cmd == '/status':
            await self.panel(sender, 'diag', panel_id)
            return True
        elif cmd == '/jobs':
            rows = self.db.execute('SELECT * FROM admin_jobs ORDER BY id DESC LIMIT 10').fetchall()
            states={'pending':'⏳ В очереди','notify':'📨 Отправляю результат','done':'✅ Завершено'}
            reply = '🕘 Последние операции\n\n' + ('\n\n'.join(f"#{r['id']} · {'Добавление' if r['action']=='add' else 'Удаление'} · {r['name']}\n{states.get(r['state'],r['state'])}\n{r['result']}" for r in rows) or 'Операций пока нет.')
        elif cmd == '/channels':
            scanner = self.app.get('scanner_store')
            platform = {'tg': 'TELEGRAM', 'telegram': 'TELEGRAM', 'twitch': 'TWITCH'}.get(parts[1].lower() if len(parts)>1 else 'tg')
            try:
                page = max(1, int(parts[2])) if len(parts)>2 else 1
            except ValueError:
                page = 1
            if not scanner:
                reply = 'Сканер ещё не запущен.'
            elif not platform:
                reply = 'Пример: /channels tg 1 или /channels twitch 1'
            else:
                names = [r[0] for r in scanner.db.execute('SELECT DISTINCT name FROM channels WHERE platform=? ORDER BY name', (platform,))]
                pages = max(1, (len(names)+39)//40); page = min(page, pages)
                reply = f'{platform}: {len(names)} источников · страница {page}/{pages}\n' + '\n'.join(names[(page-1)*40:page*40])
        elif cmd.startswith(('/add', '/del')):
            platform = 'TELEGRAM' if cmd.endswith('tg') else 'TWITCH'
            try:
                if len(parts) != 2:
                    raise ValueError(f'Пример: {cmd} username')
                name = normalize_channel(parts[1], platform)
                if cmd.startswith('/add'):
                    latest = self.db.execute("SELECT action FROM admin_jobs WHERE platform=? AND name=? AND state='pending' ORDER BY id DESC LIMIT 1", (platform, name)).fetchone()
                    if latest and latest['action'] == 'add':
                        raise ValueError('⏳ Этот канал уже в очереди на добавление.')
                    scanner = self.app.get('scanner_store')
                    if not latest and scanner and channel_exists(scanner.db, name, platform):
                        raise ValueError(f'ℹ️ Уже добавлен: {platform} {name}.')
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO admin_jobs(chat_id,message_id,action,platform,name) VALUES(?,?,?,?,?)',
                                    (sender,message['message_id'],'add' if cmd.startswith('/add') else 'delete',platform,name))
                self.signal()
                self.set_ui(sender,{})
                reply = '⏳ Операция принята. Сообщу результат после сохранения.'
            except ValueError as exc:
                reply = str(exc)
        b=self.button
        rows=[[b('⌂ Главное меню','home')]]
        if cmd in ('/status','/jobs'):
            rows.insert(0,[b('🔄 Обновить',cmd[1:])])
        elif state.get('mode')=='add':
            rows.insert(0,[b('➕ Ещё канал','add:'+state['kind']),b('📋 К списку','list:'+state['kind']+':0')])
        await self.show(sender,reply,rows,panel_id)
        return True

    async def sync_twitch(self, entries):
        """Check current logins by stable Twitch ID before applying a batch."""
        if not isinstance(entries, list) or not 1 <= len(entries) <= 20:
            raise ValueError('Expected 1 to 20 channels')
        query = 'query($id:ID!){user(id:$id){id login}}'
        updates = []
        for item in entries:
            if not isinstance(item, dict) or not re.fullmatch(r'[0-9]{1,16}', str(item.get('id'))):
                raise ValueError('Missing Twitch ID')
            name = normalize_channel(str(item.get('login', '')), 'TWITCH')
            old = normalize_channel(str(item['old']), 'TWITCH') if item.get('old') else None
            updates.append((str(item['id']), name, old))
        payload = [{'query': query, 'variables': {'id': uid}} for uid, _, _ in updates]
        old_names = [old for _, _, old in updates if old]
        if old_names:
            payload.append({'query': 'query($names:[String!]!){users(logins:$names){login}}',
                            'variables': {'names': old_names}})
        async with self.app['session'].post('https://gql.twitch.tv/gql',
                headers={'Client-Id': 'kimne78kx3ncx6brgo4mv6wki5h1ko'}, json=payload) as response:
            response.raise_for_status()
            rows = await response.json()
        if not isinstance(rows, list) or len(rows) != len(payload) or any(r.get('errors') for r in rows):
            raise RuntimeError('Twitch lookup failed')
        if old_names and rows[-1]['data']['users'] != [None] * len(old_names):
            raise ValueError('An old login is in use')
        for (uid, name, _), row in zip(updates, rows):
            user = row['data']['user']
            if not user or user['id'] != uid or user['login'].lower() != name:
                raise ValueError('Twitch identity changed')

        scanner = self.app['scanner_store']
        db = scanner.db
        with db:
            for _, name, old in updates:
                exists = channel_exists(db, name, 'TWITCH')
                if old and old != name:
                    record = db.execute("SELECT id FROM channels WHERE platform='TWITCH' AND lower(name)=?", (old,)).fetchone()
                    if not record and not exists:
                        raise ValueError('Old channel missing')
                    if record and exists:
                        db.execute("DELETE FROM channels WHERE id=?", (record[0],))
                    elif record:
                        db.execute("UPDATE channels SET name=? WHERE id=?", (name, record[0]))
                elif not exists:
                    db.execute("INSERT INTO channels(name,platform) VALUES(?,'TWITCH')", (name,))
        if 'panel_controls' in self.app:
            self.app['panel_controls'].refresh(db)
        await self.app['scanner_checkpoint'].save(scanner)
        return [name for _, name, _ in updates]

    async def join_invited_channel(self, invite, expected_title):
        """Validate a free broadcast invite and keep only the resolved channel ID."""
        from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
        from telethon.tl.functions.channels import GetParticipantRequest
        from telethon.tl.types import ChatInviteAlready
        client = self.app.get('scanner_telegram_client')
        if client is None or not client.is_connected():
            raise RuntimeError('Telegram reconnecting')
        if not isinstance(invite, str) or not re.fullmatch(r'[A-Za-z0-9_-]{10,64}', invite):
            raise ValueError('Bad invite')
        preview = await client(CheckChatInviteRequest(invite))
        channel = getattr(preview, 'chat', preview)
        if (not expected_title or channel.title != expected_title or not getattr(channel, 'broadcast', False)
                or getattr(preview, 'subscription_pricing', None) or getattr(preview, 'subscription_form_id', None)):
            raise ValueError('Unexpected channel or paid invite')
        if not isinstance(preview, ChatInviteAlready) or getattr(channel, 'left', False):
            await client(ImportChatInviteRequest(invite))
            preview = await client(CheckChatInviteRequest(invite))
        if not isinstance(preview, ChatInviteAlready):
            raise ValueError('Membership not confirmed')
        channel = preview.chat
        if not channel.broadcast or channel.title != expected_title:
            raise ValueError('Unexpected channel')
        try:
            await client(GetParticipantRequest(channel, 'me'))
        except errors.UserNotParticipantError:
            # Hidden participant lists can make the participant lookup inconclusive.
            # Confirm both the channel flags and this account's channel dialog.
            from telethon.tl.functions.channels import GetChannelsRequest
            from telethon.tl.functions.messages import GetPeerDialogsRequest
            from telethon.tl.types import InputDialogPeer
            peer = await client.get_input_entity(channel)
            current = (await client(GetChannelsRequest([peer]))).chats[0]
            if getattr(current, 'left', True) or not getattr(current, 'broadcast', False):
                raise ValueError('No active membership')
            dialogs = await client(GetPeerDialogsRequest([InputDialogPeer(peer)]))
            if not any(getattr(d.peer, 'channel_id', None) == channel.id for d in dialogs.dialogs):
                raise ValueError('No channel dialog')
        db = self.app['scanner_store'].db
        aliases = {str(channel.id), f'-100{channel.id}'}
        if channel.username:
            aliases.add(channel.username.lower())
        for row in db.execute("SELECT name FROM channels WHERE platform='TELEGRAM'"):
            if row[0].strip().lower().removeprefix('https://t.me/').strip('@/') in aliases:
                name = row[0]
                break
        else:
            name = str(channel.id)
            with db:
                db.execute("INSERT OR IGNORE INTO channels(name,platform) VALUES(?,'TELEGRAM')", (name,))
        await self.app['scanner_checkpoint'].save(self.app['scanner_store'])
        self.app['scanner_status']['telegram_total'] = db.execute(
            "SELECT count(*) FROM channels WHERE platform='TELEGRAM'").fetchone()[0]
        return {'channel': name, 'member': True}

    async def apply(self, row):
        scanner = self.app.get('scanner_store')
        if scanner is None:
            raise RuntimeError('Scanner not started')
        platform = row['platform']
        name = normalize_channel(row['name'], platform) if row['action'] == 'add' else row['name']
        db = scanner.db
        exists = channel_exists(db, name, platform)
        verify = row.get('verify_membership', False) if isinstance(row, dict) else False
        if row['action'] == 'add' and platform == 'TELEGRAM' and (not exists or verify):
            client = self.app.get('scanner_telegram_client')
            if client is None or not client.is_connected():
                raise RuntimeError('Telegram reconnecting')
            entity = await client.get_entity(int(name) if re.fullmatch(r'-100\d+', name) else name)
            is_group = not getattr(entity, 'broadcast', False)
            if is_group and not re.fullmatch(r'-100\d+', name):
                raise ValueError('Для группы укажи её ID в формате -1001234567890.')
            if not verify and is_group and getattr(entity, 'left', False):
                raise ValueError('Аккаунт сканера не состоит в этом чате.')
            if not verify and not is_group and getattr(entity, 'left', True):
                await client(JoinChannelRequest(entity))
            if verify:
                from telethon.tl.functions.channels import GetParticipantRequest
                await client(GetParticipantRequest(entity, 'me'))
            name = (entity.username or name).lower()
            for alias in (str(entity.id), f'-100{entity.id}'):
                if channel_exists(db, alias, platform):
                    name = alias
                    break
        elif row['action'] == 'add' and not exists and platform == 'TWITCH':
            query = 'query($login:String!){user(login:$login){id}}'
            async with self.app['session'].post('https://gql.twitch.tv/gql', headers={'Client-Id':'kimne78kx3ncx6brgo4mv6wki5h1ko'}, json={'query':query,'variables':{'login':name}}) as response:
                response.raise_for_status()
                data = await response.json()
            if data.get('errors'):
                raise RuntimeError('Twitch validation failed')
            if not (data.get('data') or {}).get('user'):
                raise ValueError('Twitch-канал не найден.')
        with db:
            if row['action'] == 'add':
                exists = channel_exists(db, name, platform)
                if not exists:
                    inserted = db.execute('INSERT INTO channels(name,platform) VALUES(?,?)', (name,platform))
                    if 'sites' in row.keys() and row['sites'] is not None:
                        from panel_controls import save_sites
                        save_sites(db, inserted.lastrowid, json.loads(row['sites']))
            else:
                # Compare normalized forms to support legacy @names and URL entries.
                ids = []
                for record in db.execute('SELECT id,name FROM channels WHERE platform=?', (platform,)):
                    try:
                        if normalize_channel(record['name'], platform) == name:
                            ids.append((record['id'],))
                    except ValueError:
                        pass
                db.executemany('DELETE FROM channels WHERE id=?', ids)
        if 'panel_controls' in self.app:
            self.app['panel_controls'].refresh(db)
        s = self.app.get('scanner_status', {})
        s['telegram_total'] = db.execute("SELECT count(*) FROM channels WHERE platform='TELEGRAM'").fetchone()[0]
        # Save before reporting successful completion; transient failures retry idempotently.
        await self.app['scanner_checkpoint'].save(scanner)
        s['checkpoint_at'] = int(time.time())
        return (('Уже добавлен' if exists else 'Добавлен') if row['action']=='add' else 'Убран из сканирования') + f': {platform} {name}. Сохранено в Supabase.'

    async def worker(self):
        while True:
            row = None
            try:
                row = self.db.execute("SELECT * FROM admin_jobs WHERE state IN ('pending','notify') AND due<=? ORDER BY id LIMIT 1", (time.time(),)).fetchone()
                if row:
                    if row['state'] == 'pending':
                        # Persist intent before an external subscription or changing sources.
                        await self.app['checkpoint'].save(self.bot.store)
                        try:
                            result = await asyncio.wait_for(self.apply(row), 60)
                        except errors.FloodWaitError as exc:
                            with self.db:
                                self.db.execute('UPDATE admin_jobs SET due=?,result=? WHERE id=?', (time.time()+max(5,exc.seconds), 'Telegram ограничил частоту; повтор запланирован.', row['id']))
                            self.signal()
                            continue
                        except (ValueError, errors.UsernameInvalidError, errors.UsernameNotOccupiedError, errors.ChannelPrivateError, errors.ChannelsTooMuchError):
                            result = 'Не добавлен: проверь публичный адрес и доступ аккаунта; возможно достигнут лимит подписок.'
                        with self.db:
                            self.db.execute("UPDATE admin_jobs SET state='notify',result=? WHERE id=?", (result, row['id']))
                        await self.app['checkpoint'].save(self.bot.store)
                    result = self.db.execute('SELECT result FROM admin_jobs WHERE id=?', (row['id'],)).fetchone()[0]
                    await self.show(row['chat_id'],result,[[self.button('📋 К списку','list:'+('tg' if row['platform']=='TELEGRAM' else 'tw')+':0'),self.button('⌂ Главное меню','home')]])
                    with self.db:
                        self.db.execute("UPDATE admin_jobs SET state='done' WHERE id=?", (row['id'],))
                    self.signal()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('Admin job will retry: %s', type(exc).__name__)
                if row:
                    with self.db:
                        self.db.execute("UPDATE admin_jobs SET due=?,result=CASE WHEN state='pending' THEN ? ELSE result END WHERE id=?", (time.time()+60, 'Временная ошибка; повтор через минуту.', row['id']))
                    self.signal()
            await asyncio.sleep(2)
