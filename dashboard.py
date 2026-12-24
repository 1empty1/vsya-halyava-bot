"""Owner-only inline views. Read the local checkpoint databases, never remote APIs."""
from datetime import datetime, timedelta
from html import escape
from partner_catalog import BRANDS, GROUPS, UNKNOWN, catalog as partner_groups

from promo_ocr import OCR_CHANNELS
from scanner_stats import MSK, summary

SITES = {'magic': 'MagicDrop', 'dogdrop': 'DogDrop', '100skins': '100Skins', 'betboom': 'BetBoom',
         'caser': 'Caser', 'upgrader': 'Upgrader', 'cs2gold': 'CS2Gold'}
SCREENS = {'home', 'sources', 'stats', 'yesterday', 'diag', 'ocr', 'raffles', 'partners', 'settings'}
STATES = {'online': 'в сети', 'connected': 'в сети', 'starting': 'запуск', 'ready': 'готов',
          'reconnecting': 'переподключение', 'unauthorized': 'нет доступа',
          'joining': 'вход в чаты', 'connecting': 'подключение', 'limited': 'ограничение',
          'waiting_limit': 'ожидание лимита'}


def clock(ts):
    return datetime.fromtimestamp(ts, MSK).strftime('%d.%m · %H:%M:%S') if ts else '—'


def card(title, *lines):
    return '<b>' + title + '</b>\n<blockquote>' + '\n'.join(lines) + '</blockquote>'


def youtube_card(status):
    total = status.get('youtube_channels')
    if total is None:
        return card('▶️ YouTube', 'Нет данных сканера')
    lines = ['Upgrader и Caser · обычные видео без Shorts']
    if status.get('youtube_interval'):
        lines.append(f"Интервал проверки · {status['youtube_interval'] // 60} мин")
    last = status.get('youtube_last_scan')
    current = status.get('youtube_scan')
    if current is not None and current != last:
        lines.append(f"Проверено сейчас · {current['ok'] + current['failed']} из {total}")
    if last is not None:
        lines.append('Последний цикл · ' + clock(status.get('youtube_checked_at')) + ' МСК')
        lines.append(f"Успешно · {last['ok']} из {total}   ·   Ошибок · {last['failed']}")
        skipped = total - last['ok'] - last['failed']
        if skipped > 0:
            lines.append(f'Не проверено · {skipped}')
    else:
        lines.append('Первая проверка ещё не завершена')
    if status.get('youtube_retries'):
        lines.append(f"Ожидают повторной проверки · {status['youtube_retries']}")
    return card('▶️ YouTube', *lines)


def partners(db, b, brand, page, live):
    if db is None:
        return '🔎 <b>Партнёры Twitch</b>\n\nБаза сканера пока недоступна.', []
    catalog = partner_groups(db)
    if brand not in catalog:
        buttons = [b(f'{key} · {len(catalog[key])}', f'brand:{key}:0') for key in BRANDS]
        rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
        unknown = len(catalog[UNKNOWN])
        rows.append([b(f'Без категории · {unknown}', f'brand:{UNKNOWN}:0')])
        total = len(set().union(*catalog.values()))
        return (f'🔎 <b>Партнёры Twitch</b>\n\nВсего в сканере — <b>{total}</b>\n'
                f'С известными сайтами — <b>{total-unknown}</b>\nБез категории — <b>{unknown}</b>\n\n'
                'Учитываются ссылки в профилях, постах и чатах, в том числе прошлые. '
                'Один канал может встречаться у нескольких сайтов.', rows)
    title = 'Без категории' if brand == UNKNOWN else brand
    names = catalog[brand]
    pages = max(1, (len(names)+9)//10)
    page = min(page, pages-1)
    links = [f'{"🟢" if name in live else "▫️"} <a href="https://www.twitch.tv/{escape(name)}">{escape(name)}</a>'
             for name in names[page*10:page*10+10]]
    nav = []
    if page:
        nav.append(b('‹', f'brand:{brand}:{page-1}'))
    nav.append(b(f'{page+1} / {pages}', f'brand:{brand}:{page}'))
    if page+1 < pages:
        nav.append(b('›', f'brand:{brand}:{page+1}'))
    return (f'🔎 <b>{title} · {len(names)}</b>\n🟢 В эфире по последней проверке\n\n'
            + ('\n'.join(links) or 'Нет каналов в базе.'), [nav, [b('‹ Все сайты', 'partners')]])


def render(admin, owner, screen, brand=None, page=0):
    b = admin.button
    app = admin.app
    scanner = app.get('scanner_store')
    db = scanner.db if scanner else None
    s = app.get('scanner_status', {})
    now = datetime.now(MSK)
    day = now.date() - timedelta(days=int(screen == 'yesterday'))
    data = summary(db, day)
    counts = dict(db.execute('SELECT platform,count(*) FROM channels GROUP BY platform')) if db else {}
    compact = admin.bot.store.get(f'compact:{owner}', '0') == '1'
    rows = []

    def value(key):
        return escape(str(s.get(key, '—')))

    def state(key):
        return STATES.get(s.get(key), value(key))

    def number(key):
        return counts.get(key, 0) if db else '—'

    def amount(kind, name=None):
        if data is None:
            return '—'
        group = data.get(kind, {})
        return group.get(name, 0) if name else sum(group.values())

    period = 'Вчера' if screen == 'yesterday' else 'Сегодня'
    if data is not None:
        period += ' с ' + next(iter(data.get('start', {})), '00:00') + ' МСК'
    else:
        period += ' · нет данных'
    coverage = f"{value('twitch_live_joined')} / {value('twitch_live_total')}"
    channels = f"Telegram  <b>{number('TELEGRAM')}</b>   ·   Twitch  <b>{number('TWITCH')}</b>   ·   VK  <b>{number('VK')}</b>"
    channels += f"\nYouTube  <b>{value('youtube_channels')}</b>"
    totals = f"Промокоды  <b>{amount('promo')}</b>   ·   Розыгрыши  <b>{amount('raffle')}</b>"
    if screen == 'home':
        if not db or any(s.get(k) in (None, 'starting', 'joining', 'connecting') for k in ('telegram','twitch','vk')):
            status = '🕓 Подключение источников'
        elif (any(s[k] not in ('connected','online') for k in ('telegram','twitch','vk'))
              or not app.get('healthy', True) or not app.get('checkpoint_healthy', True)):
            status = '🟠 Проверь диагностику'
        elif s.get('twitch_live_unmonitored'):
            status = f"🟠 Вне охвата Twitch · {value('twitch_live_unmonitored')}"
        else:
            status = '🟢 Источники подключены'
        text = f'🎛 <b>Центр управления</b>\n{status}\n\n'
        if compact:
            text += card(period, totals, f'Twitch в эфире  {coverage}')
        else:
            text += card('📡 Источники', channels, f'Читаем чаты в эфире  <b>{coverage}</b>') + '\n\n'
            text += card('📊 ' + period, totals, f"Повторы ссылок  <b>{amount('repeat')}</b>")
        rows = [[b('📡 Источники','sources'), b('👥 Пользователи','users:0')],
                [b('📊 Статистика','stats'), b('🩺 Диагностика','diag')],
                [b('📷 OCR','ocr'), b('🎁 Розыгрыши','raffles')],
                [b('🔎 Партнёры','partners'), b('⚙️ Настройки','settings')]]
    elif screen == 'sources':
        vk = ', '.join(escape(r[0]) for r in db.execute("SELECT name FROM channels WHERE platform='VK' LIMIT 5")) if db else ''
        text = card('📡 Источники', channels, 'VK · ' + (vk or '—')) + '\n\n' + youtube_card(s)
        rows = [[b('✈️ Telegram','list:tg:0'), b('🟣 Twitch','list:tw:0')],
                [b('＋ Telegram','add:tg'), b('＋ Twitch','add:tw')], [b('🕘 Операции','jobs')]]
    elif screen in ('stats','yesterday'):
        total, active, banned = admin.db.execute("""SELECT count(*),count(*) FILTER(WHERE active=1 AND banned=0
            AND EXISTS(SELECT 1 FROM preferences WHERE user_id=users.id)),count(*) FILTER(WHERE banned=1) FROM users""").fetchone()
        text = card('📊 ' + period, totals, f"Повторы ссылок на розыгрыши  {amount('repeat')}") + '\n\n'
        text += card('🔑 Сохранённые коды', *(f'{name}  {amount("promo",name.upper())}' for name in ('Telegram','Twitch','VK')))
        text += '\n\n' + card('👥 Сейчас', f'Пользователи  {total}   ·   С подписками  {active}', f'Заблокированы  {banned}')
        rows = [[b('‹ Вчера','yesterday') if screen == 'stats' else b('Сегодня ›','stats'), b('🎁 Розыгрыши','raffles')]]
    elif screen == 'diag':
        pending = admin.db.execute("SELECT count(*) FROM deliveries WHERE state='pending'").fetchone()[0]
        missing = ', '.join(s.get('twitch_missing_live', [])[:10])
        text = card('🩺 Подключения', *(f'{name}  ·  {state(name.lower())}' for name in ('Telegram','Twitch','VK')))
        text += '\n\n' + card('🟣 Twitch', 'В эфире под наблюдением  ' + coverage,
            f"Все чаты  {value('twitch_channels')} / {value('twitch_limit')}   ·   Вход  {value('twitch_pending')}",
            'Вне охвата  ' + (escape(missing) or value('twitch_live_unmonitored')),
            'Последнее сообщение  ' + clock(s.get('twitch_last_message_at')))
        text += '\n\n' + card('📬 Доставка', f'В очереди личных сообщений  {pending}',
            "В очереди группы  " + value('group_pending'),
            'Webhook  ·  ' + ('повтор' if app.get('healthy') is False else 'в норме'),
            'Сохранение бота  ·  ' + ('повтор' if app.get('checkpoint_healthy') is False else 'в норме'),
            'Копия сканера  ' + clock(s.get('checkpoint_at')))
        from bandwidth import traffic
        text += '\n\n' + card('📶 Исходящий трафик · оценка UTC',
            f'Сегодня {traffic.day_bytes/1e6:.1f} МБ  ·  Месяц {traffic.month_bytes/1e9:.2f} ГБ',
            f'Интервал фоновых проверок ×{traffic.factor}',
            'По сервисам, без сетевых накладных расходов',
            *(f'{name}  {size/1e6:.1f} МБ' for name, size in traffic.by_source.most_common()))
        text += '\n\n' + youtube_card(s)
        rows = [[b('🕘 Операции','jobs'), b('📷 OCR','ocr')]]
    elif screen == 'ocr':
        text = card('📷 Распознавание · ' + state('ocr'), 'Обработка  ' + value('ocr_backend'),
            f"В очереди  {s.get('ocr_pending',0)}   ·   Кодов с запуска  {s.get('ocr_codes_sent',0)}",
            'Последнее фото  ' + clock(s.get('ocr_last_processed_at')),
            'Время обработки  ' + (value('ocr_last_seconds') + ' с' if 'ocr_last_seconds' in s else '—'),
            f"Ожидание  {s.get('ocr_wait_seconds','—')} с  ·  Всего  {s.get('ocr_total_seconds','—')} с",
            'Новый пост' if s.get('ocr_live_seen') else 'Восстановление' if 'ocr_total_seconds' in s else '')
        text += '\n\n<b>Каналы OCR</b>\n' + '\n'.join('@'+x for x in sorted(OCR_CHANNELS))
        if s.get('ocr_last_error'):
            text += '\n\nПоследняя ошибка  ' + value('ocr_last_error')
    elif screen == 'raffles':
        cursor = None
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE name='cs2gold_raffle_monitor'").fetchone():
            cursor = db.execute('SELECT next_raffle_id FROM cs2gold_raffle_monitor WHERE singleton=1').fetchone()
        text = card('🎁 ' + period, *(f'{label}  <b>{amount("raffle",key)}</b>' for key,label in SITES.items()))
        text += '\n\nНовые розыгрыши после фильтра повторов.\nСледующий CS2Gold  ' + (f'№{cursor[0]}' if cursor else '—')
    elif screen == 'partners':
        text, rows = partners(db,b,brand,page,set(s.get('twitch_live_channels',[])))
    else:
        group_sites = [('betboom', 'BetBoom'), ('upgrader', 'Upgrader'), ('caser', 'Caser')]
        group_lines = []
        group_buttons = []
        for key, label in group_sites:
            enabled = admin.bot.store.get(f'group_delivery:{key}', '0') == '1'
            group_lines.append(f"{'✅' if enabled else '🚫'} {label} · {'в общей группе' if enabled else 'только в личке'}")
            group_buttons.append(b(('✅ ' if enabled else '🚫 ') + label, f'group:{key}'))
        text = ('⚙️ <b>Настройки</b>\n\n'
                'Переключатели ниже управляют только общей группой.\n'
                'Личные подписки пользователей сохраняются независимо.\n\n'
                '<b>Общая группа</b>\n' + '\n'.join(group_lines))
        rows = [[b(('' if compact else '✓ ')+'Подробно','view:0'),b(('✓ ' if compact else '')+'Кратко','view:1')],
                group_buttons,
                [b('🔔 Мои подписки','subscriptions'),b('🕘 Операции','jobs')]]
    refresh = f'brand:{brand}:{page}' if brand in GROUPS else screen
    footer = [b('‹ Меню','home')] if screen != 'home' else []
    footer.append(dict(b('↻ Обновить',refresh), style='primary'))
    rows.append(footer)
    return text + now.strftime('\n\n<i>Обновлено в %H:%M:%S МСК</i>'), rows
