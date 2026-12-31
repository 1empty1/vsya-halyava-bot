"""Private Telegram Mini App. The shell is public, all data and changes require signed initData."""
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from statistics import median
import time
from urllib.parse import parse_qsl

from aiohttp import web
from admin import channel_exists, normalize_channel
from bandwidth import traffic
from bot import CATEGORIES
import deadline_alerts
import monitor_panel
import delivery_rules
from panel_controls import GROUPS, INTERVALS, OPTIONS, checked_sites, group_on, save_sites
from partner_catalog import BRANDS, catalog
from promo_ocr import OCR_CHANNELS
from scanner_stats import MSK, summary

ROOT = Path(__file__).parent
NO_STORE = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff'}
YOUTUBE = json.loads((ROOT/'youtube_channels.json').read_text(encoding='utf8'))


def panel_url():
    base = os.getenv('RENDER_EXTERNAL_URL', '').rstrip('/')
    if re.fullmatch(r'https://[a-zA-Z0-9.-]+', base):
        return base + '/panel/'


def authenticate(raw, bot):
    if not raw or len(raw) > 8192:
        raise web.HTTPUnauthorized()
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError()
        signature = fields.pop('hash')
        content = '\n'.join(f'{k}={fields[k]}' for k in sorted(fields))
        secret = hmac.digest(b'WebAppData', bot.token.encode(), 'sha256')
        expected = hmac.digest(secret, content.encode(), 'sha256').hex()
        if not hmac.compare_digest(signature, expected) or not -30 <= time.time()-int(fields['auth_date']) <= 1800:
            raise ValueError()
        user_id = json.loads(fields['user'])['id']
        if type(user_id) is not int:
            raise ValueError()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise web.HTTPUnauthorized() from None
    if user_id not in bot.admin.owners or bot.store.is_banned(user_id):
        raise web.HTTPForbidden()
    return user_id


def sources(db, status):
    auto = {}
    for site, names in catalog(db, manual=False).items():
        if site in BRANDS:
            for name in names:
                auto.setdefault(name, []).append(site)
    live = set(status.get('twitch_live_channels', []))
    joined = set(status.get('twitch_joined_channels', []))
    out = []
    for row in db.execute("""SELECT id,platform,name,sites,paused,ocr FROM channels LEFT JOIN
                           source_control ON channel_id=channels.id ORDER BY platform,name COLLATE NOCASE"""):
        uid, platform, name, sites, paused, ocr = row
        try:
            key = normalize_channel(name, platform)
        except ValueError:
            key = name.lower()
        inferred = sorted(auto.get(key, [])) if platform == 'TWITCH' else []
        label = ''
        if platform == 'TWITCH' and status.get('twitch') == 'connected' and 'twitch_live_channels' in status:
            label = ('В эфире · чат читается' if key in joined else 'Вне охвата') if key in live else (
                'Офлайн · чат читается' if key in joined else 'Офлайн')
        out.append(dict(id=uid, platform=platform, name=name, auto=inferred, manual=sites is not None,
                        sites=inferred if sites is None else sites.split(), paused=bool(paused),
                        ocr=bool(ocr) if ocr is not None else key in OCR_CHANNELS,
                        allowOcr=platform=='TELEGRAM' and not key.startswith('-100') and not key.isdigit(),
                        label=label))
    out.extend(dict(id=uid, name=name, platform='YOUTUBE', sites=[]) for uid, name in YOUTUBE.items())
    out.extend(dict(id=name, name=name, platform='KICK', sites=[], label=phase)
               for name, phase in status.get('kick_channels', {}).items())
    return out


def profiles(db):
    rows = {}
    if monitor_panel.available(db):
        for slug, kind, uid, enabled, fails, checked, error in db.execute("""
            SELECT slug,kind,id,enabled,fail_count,last_checked,last_error FROM referral_targets
            WHERE site='caser' AND kind IN ('wheel','profile') ORDER BY slug"""):
            rows.setdefault(slug, {'slug': slug})[kind] = dict(
                id=uid, enabled=bool(enabled), error=monitor_panel.reason(error) if fails else '',
                checked=checked)
    return list(rows.values())


def site_state(db, s, controls):
    report = s.get('referrals', {})
    details = dict(caser=report, upgrader=report.get('upgrader', {}), cs2gold=s.get('cs2gold', {}),
                   harrydropper=s.get('harrydropper', {}))
    sites = {}
    for key, choices in INTERVALS.items():
        r = details[key]
        interval = controls.interval(key)
        fields = ('checked', 'total', 'running', 'next_id', 'cursor', 'owner_enabled',
                  'recipient_configured', 'pending_links', 'retry_at')
        data = {k: r[k] for k in fields if k in r}
        if key == 'harrydropper':
            recipient = controls.store.harry_free_id
            data['owner_enabled'] = bool(recipient and not controls.store.is_banned(recipient)
                                         and 'harrydropper' in controls.store.preferences(recipient))
        if key in ('upgrader', 'caser') and monitor_panel.available(db):
            data['targets'], data['failed'] = db.execute(
                'SELECT count(*),count(CASE WHEN fail_count>0 THEN 1 END) FROM referral_targets '
                'WHERE site=? AND enabled=1', (key,)).fetchone()
        sites[key] = dict(**data, interval=interval, choices=sorted(set(choices) | {interval}),
                          paused=controls.paused(key), error=bool(r.get('cycle_error') or r.get('last_error')),
                          at=r.get('finished_at') or r.get('checked_at'))
    return sites


def people(store, owners):
    prefs = {}
    for uid, cat in store.db.execute('SELECT user_id,category FROM preferences'):
        if cat in CATEGORIES:
            prefs.setdefault(uid, []).append(cat)
    return [dict(id=uid, name=name, login=login, active=bool(active), banned=bool(banned),
                 owner=uid in owners, prefs=prefs.get(uid, []))
            for uid, name, login, active, banned in store.db.execute(
                'SELECT id,display_name,username,active,banned FROM users ORDER BY id')]


def snapshot(app, uid):
    bot, controls = app['bot'], app['panel_controls']
    store, db = bot.store, app['scanner_store'].db
    s = app['scanner_status']
    allowed = ('telegram', 'twitch', 'vk', 'kick', 'twitch_live_total', 'twitch_live_joined',
               'twitch_missing_live', 'twitch_last_message_at', 'youtube_last_scan', 'youtube_checked_at',
               'ocr', 'ocr_backend', 'ocr_total_seconds', 'ocr_pending', 'ocr_last_processed_at',
               'ocr_last_error', 'storage_ok', 'checkpoint_at', 'group_pending')
    status = {k: s[k] for k in allowed if k in s}
    status['healthy'] = app.get('checkpoint_healthy', True) and app.get('healthy', True)
    journal = app['panel_journal']
    days, durations = [], journal.days()
    today = datetime.now(MSK).date()
    for i in range(7):
        day = today - timedelta(days=i)
        counts = summary(db, day)
        days.append(dict(date=day.strftime('%d.%m'), known=counts is not None,
                         promo=sum((counts or {}).get('promo', {}).values()),
                         raffle=sum((counts or {}).get('raffle', {}).values()),
                         median=median(durations[i]) if durations[i] else None))
    times = sum(durations, [])
    queue = [dict(id=row['id'], state=row['state'], attempts=row['attempts'], at=row['queued_at'],
                  categories=[delivery_rules.category(k) for k in json.loads(row['categories'])
                              if k in delivery_rules.RULES or k in CATEGORIES or k=='deadline'],
                  retry=row['state']=='failed' and store.still_wanted(row))
             for row in store.db.execute("""SELECT * FROM deliveries WHERE state IN ('pending','failed')
                                           ORDER BY id DESC LIMIT 80""")]
    totals = dict(store.db.execute("""SELECT state,count(*) FROM deliveries
                                      WHERE state IN ('pending','failed') GROUP BY state"""))
    jobs = [dict(row) for row in store.db.execute(
        'SELECT name,platform,state,result FROM admin_jobs ORDER BY id DESC LIMIT 12')]
    return dict(uid=uid, now=int(time.time()), status=status, days=days,
                median=median(times) if times else None, events=list(journal.events),
                sources=sources(db, s), brands=list(BRANDS), sites=site_state(db, s, controls),
                profiles=profiles(db), users=people(store, bot.admin.owners), categories=CATEGORIES,
                queue=queue, totals=totals, jobs=jobs, traffic=traffic.report(),
                groups={k: group_on(store, k) for k in GROUPS}, settings=controls.settings,
                recipient=store.harry_free_id,
                deadlines=controls.settings.get('deadlines', deadline_alerts.DEFAULTS),
                routes={k: delivery_rules.audience(store, k) for k in delivery_rules.RULES},
                legacy_owner=[k for k in delivery_rules.OWNER_ONLY if delivery_rules.legacy_owner(store, k)],
                audit=json.loads(store.get('panel:audit', '[]')))


def require(test, message='Данные изменились. Обнови панель.'):
    if not test:
        raise ValueError(message)


def mutate(app, uid, data):
    bot, controls = app['bot'], app['panel_controls']
    store, db = bot.store, app['scanner_store'].db
    act, item, val = data.get('action'), data.get('id'), data.get('value')
    require(type(item) in (int, str) and len(str(item)) < 100)
    if type(item) is int:
        require(0 < item < 2**63)
    label = str(item)
    if act == 'source_add':
        require(item in ('TWITCH', 'TELEGRAM') and isinstance(val, str) and len(val) <= 160)
        name = normalize_channel(val, item)
        selected = checked_sites(data.get('sites'))
        require(not channel_exists(db, name, item), 'Источник уже есть. Открой его карточку.')
        require(not store.db.execute("""SELECT 1 FROM admin_jobs WHERE platform=? AND name=?
                                  AND state='pending'""", (item, name)).fetchone(), 'Канал уже ожидает проверки.')
        with store.db:
            store.db.execute("""INSERT INTO admin_jobs(chat_id,message_id,action,platform,name,sites)
                              VALUES(?,?,'add',?,?,?)""", (uid, -secrets.randbits(52), item, name,
                                                         json.dumps(selected) if selected else None))
        result = f'{name} · добавление передано на проверку'
    elif act in ('partners', 'pause', 'ocr', 'remove'):
        channel = db.execute("SELECT name,platform FROM channels WHERE id=?", (item,)).fetchone()
        require(channel and channel[0] == data.get('name') and channel[1] == data.get('platform')
                and channel[1] in ('TWITCH', 'TELEGRAM'))
        name, platform = channel
        with db:
            if act == 'partners':
                save_sites(db, item, val)
                result = name + ' · ' + ('Авто' if val is None else ', '.join(val) or 'Без привязки')
            elif act == 'remove':
                require(val is True)
                db.execute('DELETE FROM channels WHERE id=?', (item,))
                result = name + ' · убран из сканера'
            else:
                require(type(val) is bool)
                if act == 'ocr':
                    require(platform == 'TELEGRAM' and not normalize_channel(name, platform).lstrip('-').isdigit())
                column = 'ocr' if act == 'ocr' else 'paused'
                db.execute(f"""INSERT INTO source_control(channel_id,{column}) VALUES(?,?)
                            ON CONFLICT(channel_id) DO UPDATE SET {column}=excluded.{column}""", (item, int(val)))
                result = name + (' · OCR' if act=='ocr' else ' · пауза') + (' вкл.' if val else ' выкл.')
        controls.refresh(db)
        bot.admin.request_checkpoint()
    elif act == 'ban':
        require(type(item) is int and item not in bot.admin.owners and type(val) is bool)
        require(store.db.execute('SELECT 1 FROM users WHERE id=?', (item,)).fetchone())
        require(store.is_banned(item) != val)
        store.set_banned(item, val)
        result = label + (' · заблокирован' if val else ' · разблокирован')
    elif act == 'deadlines':
        require(item == 'owner' and uid == store.harry_free_id and uid in bot.admin.owners,
                'Настройка доступна только владельцу рассылки.')
        require(deadline_alerts.valid(val), 'Проверь значения фильтров.')
        require(data.get('previous') == controls.settings.get('deadlines', deadline_alerts.DEFAULTS))
        controls.save('deadlines', val)
        result = ('Выгодные розыгрыши · только владельцу · от ' + str(val['minimum']) +
                  ' ₽ · за ' + str(val['minutes']) + ' мин' if val['enabled'] else 'Напоминания выключены')
    elif act == 'route':
        result = delivery_rules.save(store, item, val, data.get('previous'))
    elif act == 'group':
        require(item in GROUPS and type(val) is bool and group_on(store, item) != val)
        if item == 'caser':
            store.set('group_delivery:caser_wheel', int(group_on(store, 'caser_wheel')))
        store.set('group_delivery:' + item, int(val))
        result = label + (' · группа включена' if val else ' · группа отключена')
    elif act == 'retry':
        row = store.db.execute("SELECT * FROM deliveries WHERE id=? AND state='failed'", (item,)).fetchone()
        require(row and store.still_wanted(row) and store.db.execute(
            'SELECT 1 FROM users WHERE id=? AND active=1', (row['user_id'],)).fetchone(),
            'Повтор недоступен. Проверь статус и подписку.')
        with store.db:
            store.db.execute("UPDATE deliveries SET state='pending',due=0 WHERE id=? AND state='failed'", (item,))
        bot.delivery_ready.set()
        result = 'Повтор одной отправки · №' + label
    elif act == 'caser_add':
        require(isinstance(item, str) and re.fullmatch('[a-z0-9_-]{2,80}', item))
        result = monitor_panel.add_profile(db, 'https://raffles.caser.new/' + item)
        require(result.startswith('Добавлен'), result)
        bot.admin.request_checkpoint()
    elif act == 'target':
        require(type(val) is bool)
        with db:
            require(db.execute("""UPDATE referral_targets SET enabled=? WHERE id=? AND site='caser'
                         AND kind IN ('wheel','profile') AND slug=? AND enabled<>?""",
                               (int(val), item, data.get('slug'), int(val))).rowcount)
        result = 'Caser · ' + data['slug'] + (' · включено' if val else ' · пауза')
        bot.admin.request_checkpoint()
    elif act in ('interval', 'site_pause', 'check'):
        require(item in INTERVALS and item in controls.defaults)
        if act == 'check':
            controls.request(item)
            result = label + ' · запрошена проверка'
        else:
            if act == 'interval':
                require(type(val) is int and val in INTERVALS[item])
                controls.save('interval:'+item, val)
                result = label + f' · интервал {val} с'
            else:
                require(type(val) is bool)
                controls.save('pause:'+item, val)
                result = label + (' · пауза' if val else ' · возобновлено')
            controls.wake[item].set()
    elif act == 'option':
        require(item in OPTIONS and type(val) is type(OPTIONS[item][0]) and val in OPTIONS[item])
        controls.save(item, val)
        traffic.economy = controls.settings['economy']
        result = dict(ocr_seconds='Лимит OCR', ocr_retry='Повтор OCR', economy='Экономия трафика',
                      alerts='Предупреждения', threshold='Порог задержки')[item] + ' · ' + (
                      ('вкл.' if val else 'выкл.') if type(val) is bool else f'{val} с')
    else:
        raise ValueError('Неизвестное действие')
    audit = json.loads(store.get('panel:audit', '[]'))
    audit.insert(0, dict(uid=uid, at=int(time.time()), text=result))
    store.set('panel:audit', json.dumps(audit[:80], ensure_ascii=False))
    bot.admin.signal()
    return result


def register(app):
    tickets = {}

    async def asset(request):
        name = request.match_info.get('file', 'index.html')
        headers = dict(NO_STORE)
        headers['Content-Security-Policy'] = ("default-src 'none'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self'; "
            "img-src 'self' data: https://raffles.caser.new/skin/ https://raffles.upgrader.vip/skin/; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'self' https://web.telegram.org")
        return web.FileResponse(ROOT/'panel'/name, headers=headers)

    async def api(request):
        uid = authenticate(request.headers.get('X-Telegram-Init-Data', ''), app['bot'])
        if not app.get('scanner_store') or not monitor_panel.available(app['scanner_store'].db):
            raise web.HTTPServiceUnavailable(text='Сканер запускается')
        result = ''
        if request.method == 'POST':
            if request.content_type != 'application/json' or (request.content_length or 0) > 8192:
                raise web.HTTPBadRequest()
            try:
                data = await request.json()
                ticket = tickets.get(uid)
                if not isinstance(data, dict) or not ticket or data.get('ticket') != ticket:
                    raise web.HTTPConflict(text='Данные устарели. Обнови панель.')
                if app.get('checkpoint_healthy') is False or app['scanner_status'].get('storage_ok') is False:
                    raise web.HTTPServiceUnavailable(text='Хранилище недоступно')
                tickets.clear()
                result = mutate(app, uid, data)
            except (TypeError, ValueError, OverflowError, RecursionError) as exc:
                msg = str(exc) if type(exc) is ValueError else 'Проверь данные запроса'
                return web.json_response({'error': msg}, status=400, headers=NO_STORE)
        payload = snapshot(app, uid)
        tickets[uid] = secrets.token_urlsafe(24)
        payload.update(ticket=tickets[uid], result=result)
        response = web.json_response(payload, headers=NO_STORE,
                                     dumps=lambda obj: json.dumps(obj, ensure_ascii=False, separators=(',', ':')))
        response.enable_compression()
        return response

    async def draws(request):
        authenticate(request.headers.get('X-Telegram-Init-Data', ''), app['bot'])
        if not app.get('panel_draws'):
            raise web.HTTPServiceUnavailable()
        response = web.json_response(app['panel_draws'].snapshot(app['panel_controls']), headers=NO_STORE)
        response.enable_compression()
        return response

    app.router.add_get('/panel/draws', draws)
    app.router.add_get('/panel/', asset)
    app.router.add_get(r'/panel/{file:app\.js|style\.css|icons\.js}', asset)
    app.router.add_get('/panel/api', api)
    app.router.add_post('/panel/api', api)
