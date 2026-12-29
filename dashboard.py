"""Owner-only inline views. Read the local checkpoint databases, never remote APIs."""
from datetime import datetime, timedelta
from html import escape
from partner_catalog import BRANDS, GROUPS, UNKNOWN, catalog as partner_groups

from promo_ocr import OCR_CHANNELS
import monitor_panel
from scanner_stats import MSK, summary

SITES = {'magic': 'MagicDrop', 'dogdrop': 'DogDrop', '100skins': '100Skins', 'betboom': 'BetBoom',
         'harrydropper': 'HarryDropper',
         'caser': 'Caser', 'upgrader': 'Upgrader', 'cs2gold': 'CS2Gold'}
SCREENS = {'home', 'sources', 'stats', 'yesterday', 'diag', 'ocr', 'raffles', 'partners', 'settings', 'week', 'audience', 'delivery', 'sites', 'traffic'}
STATES = {'online': 'в сети', 'connected': 'в сети', 'starting': 'запуск', 'ready': 'готов',
          'partial': 'частично', 'retrying': 'повтор подключения',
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
    if status.get('youtube_fallback_ok'):
        lines.append(f"Через вкладку «Видео» · {status['youtube_fallback_ok']}")
    if status.get('youtube_api_enabled'):
        lines.append(f"Через YouTube Data API · {status.get('youtube_api_ok',0)}")
    if status.get('youtube_page_pause_seconds'):
        lines.append('Резервные страницы на паузе по лимиту YouTube')
    if status.get('youtube_errors'):
        reasons = {'UnavailableChannel': 'канал недоступен', 'ValueError': 'нет подтверждения',
                   'TimeoutError': 'тайм-аут'}
        lines.append(' · '.join(f'{escape(reasons.get(key,key))} ×{n}'
                                for key,n in sorted(status['youtube_errors'].items())))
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
    report = s.get('referrals', {})
    if screen == 'home':
        if not db or any(s.get(k) in (None, 'starting', 'joining', 'connecting') for k in ('telegram','twitch','vk')):
            status = '🕓 Подключение источников'
        elif (any(s[k] not in ('connected','online') for k in ('telegram','twitch','vk'))
              or s.get('storage_ok') is False or report.get('cycle_error') or report.get('upgrader', {}).get('cycle_error')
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
        if report.get('finished_at'):
            enabled = [r for r in monitor_panel.wheel_rows(db) if r['enabled']]
            live = sum(r['slug'] in report['active'] and not r['fail_count'] for r in enabled)
            errors = sum(bool(r['fail_count']) for r in enabled)
            text += f"\n\n🎡 Колёса Caser · активных {live} · ошибок {errors}"
        if s.get('youtube_last_scan'):
            missed = s.get('youtube_channels',0)-s['youtube_last_scan']['ok']
            if missed > 0:
                text += f"\n⚠️ YouTube · не проверено {missed}"
        rows = [[b('🎡 Колёса Caser','wheels:all:0'), b('🌐 Сайты','sites')],
                [b('📈 Аналитика','stats'), b('📬 Доставка','delivery')],
                [b('📡 Источники','sources'), b('👥 Пользователи','users:0')],
                [b('🩺 Диагностика','diag'), b('⚙️ Настройки','settings')],
                [b('🔍 Найти пользователя, канал или колесо','find')]]
    elif screen == 'week':
        text = monitor_panel.weekly(db, day)
        rows = [[b('‹ Аналитика','stats'), b('🎁 По сайтам','raffles')]]
    elif screen == 'audience':
        text = monitor_panel.audience(admin.db)
        rows = [[b('👥 Пользователи','users:0'), b('📬 Доставка','delivery')]]
    elif screen == 'delivery':
        text = monitor_panel.delivery(admin.db, s)
        rows = [[b('👥 Подписки','audience'), b('🩺 Диагностика','diag')]]
    elif screen == 'traffic':
        from bandwidth import traffic
        text = card('📶 Исходящий трафик · оценка UTC',
            f'Сегодня {traffic.day_bytes/1e6:.1f} МБ  ·  Месяц {traffic.month_bytes/1e9:.2f} ГБ',
            f'Интервал фоновых проверок ×{traffic.factor}',
            'По сервисам, без сетевых накладных расходов',
            *(f'{escape(name)}  {size/1e6:.1f} МБ' for name, size in traffic.by_source.most_common()))
        rows = [[b('‹ Диагностика','diag')]]
    elif screen == 'sites':
        text = '🌐 <b>Автопроверка сайтов</b>'
        for title, stats in [('Upgrader', report.get('upgrader', {})), ('Caser', report)]:
            lines = []
            if stats.get('running'):
                lines.append(f"Проверено · {stats['checked']} / {stats['total']}")
            if stats.get('cycle_error'):
                lines.append('⚠️ Цикл прерван · ' + monitor_panel.reason(stats['cycle_error']))
            if stats.get('finished_at'):
                lines.append(f"Последний обход · {clock(stats['finished_at'])} МСК · {stats['seconds']} с")
                lines.append(f"Передано на рассылку · {stats.get('last', stats).get('published', 0)}")
            if title == 'Upgrader' and stats.get('previous_429') is not None:
                lines += [f"Запросов · {stats['requests']}   Без повторного запроса · {stats['saved_requests']}",
                          f"Ответов 429 за обход · {stats['hits_429']}",
                          f"Адресов с 429 · {stats['previous_429']} → {stats['remaining_429']}"]
                if stats.get('retry_at', 0) > now.timestamp():
                    lines.append('⏳ Пауза до ' + clock(stats['retry_at']) + ' МСК')
            text += '\n\n' + card(title, *(lines or ['Ожидание проверки']))
        if monitor_panel.available(db):
            labels = {'wheel': 'колёса', 'profile': 'профили', 'raffle': 'ссылки'}
            for site, kind, total, checked, failed in db.execute('''SELECT site,kind,count(*),count(last_checked),
                    sum(fail_count>0) FROM referral_targets WHERE enabled=1 GROUP BY site,kind ORDER BY site,kind'''):
                text += '\n\n' + card(f"{SITES.get(site,escape(site))} · {labels.get(kind,escape(kind))}",
                    f'Всего {total} · успешно {checked-failed} · ошибок {failed} · ожидают {total-checked}')
            text += '\n\nПо последнему ответу каждого адреса. Профили Caser проверяют билеты.'
        rows = [[b('🎡 Колёса','wheels:all:0'), b('⚠️ Все ошибки','failures:0')],
                [b('＋ Caser','caseradd'), b('🎁 Находки','raffles')]]
    elif screen == 'sources':
        vk = ', '.join(escape(r[0]) for r in db.execute("SELECT name FROM channels WHERE platform='VK' LIMIT 5")) if db else ''
        text = card('📡 Источники', channels, 'VK · ' + (vk or '—')) + '\n\n' + youtube_card(s)
        rows = [[b('✈️ Telegram','list:tg:0'), b('🟣 Twitch','list:tw:0')],
                [b('🔎 Партнёры Twitch','partners'), b('📷 OCR','ocr')], [b('🕘 Операции','jobs'), b('🔍 Поиск','find')]]
    elif screen in ('stats','yesterday'):
        text = card('📊 ' + period, totals, f"Повторы ссылок на розыгрыши  {amount('repeat')}") + '\n\n'
        text += card('🔑 Сохранённые коды', *(f'{name}  {amount("promo",name.upper())}' for name in ('Telegram','Twitch','VK','Kick')))
        rows = [[b('‹ Вчера','yesterday') if screen == 'stats' else b('Сегодня ›','stats'), b('📈 7 дней','week')],
                [b('🎁 По сайтам','raffles'), b('👥 Подписчики','audience')]]
    elif screen == 'diag':
        missing = ', '.join(s.get('twitch_missing_live', [])[:10])
        text = card('🩺 Подключения', *(f'{name}  ·  {state(name.lower())}' for name in ('Telegram','Twitch','VK','Kick')))
        for name, status in s.get('kick_channels', {}).items():
            text += f'\n  {escape(name)} · {STATES.get(status, "—")}'
        text += '\n\n' + card('🟣 Twitch', 'В эфире под наблюдением  ' + coverage,
            f"Все чаты  {value('twitch_channels')} / {value('twitch_limit')}   ·   Вход  {value('twitch_pending')}",
            'Вне охвата  ' + (escape(missing) or value('twitch_live_unmonitored')),
            'Последнее сообщение  ' + clock(s.get('twitch_last_message_at')))
        text += '\n\n' + card('💾 Сохранение',
            'Webhook · ' + ('повтор' if app.get('healthy') is False else 'в норме'),
            'Бот · ' + ('повтор' if app.get('checkpoint_healthy') is False else 'в норме'),
            'Сканер · ' + ('ошибка · ' if s.get('storage_ok') is False else '') + clock(s.get('checkpoint_at')))
        last = s.get('youtube_last_scan')
        if last:
            total = s.get('youtube_channels', 0)
            text += f"\n\n▶️ YouTube · {last['ok']} из {total} · Ошибок · {last['failed']}"
            if total > last['ok'] + last['failed']:
                text += f"\nНе проверено · {total-last['ok']-last['failed']}"
        rows = [[b('📶 Трафик','traffic'), b('📷 OCR','ocr')], [b('🌐 Сайты','sites'), b('📡 Источники','sources')]]
    elif screen == 'ocr':
        text = card('📷 Распознавание · ' + state('ocr'), 'Обработка  ' + value('ocr_backend'),
            f"В очереди  {s.get('ocr_pending',0)}   ·   Кодов с запуска  {s.get('ocr_codes_sent',0)}",
            'Последнее фото  ' + clock(s.get('ocr_last_processed_at')),
            'Время обработки  ' + (value('ocr_last_seconds') + ' с' if 'ocr_last_seconds' in s else '—'),
            f"Ожидание  {s.get('ocr_wait_seconds','—')} с  ·  Всего  {s.get('ocr_total_seconds','—')} с",
            'Новый пост' if s.get('ocr_live_seen') else 'Восстановление' if 'ocr_total_seconds' in s else '')
        from panel_controls import ocr_names
        text += '\n\n<b>Каналы OCR</b>\n' + '\n'.join('@'+escape(x) for x in sorted(ocr_names(db))[:75])
        if s.get('ocr_last_error'):
            text += '\n\nПоследняя ошибка  ' + value('ocr_last_error')
    elif screen == 'raffles':
        cursor = None
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE name='cs2gold_raffle_monitor'").fetchone():
            cursor = db.execute('SELECT next_raffle_id FROM cs2gold_raffle_monitor WHERE singleton=1').fetchone()
        text = card('🎁 ' + period, *(f'{label}  <b>{amount("raffle",key)}</b>' for key,label in SITES.items()))
        text += '\n\nНовые розыгрыши после фильтра повторов.\nСледующий CS2Gold  ' + (f'№{cursor[0]}' if cursor else '—')
        rows = [[b('🌐 Проверки сайтов','sites'), b('‹ Аналитика','stats')]]
    elif screen == 'partners':
        text, rows = partners(db,b,brand,page,set(s.get('twitch_live_channels',[])))
    else:
        group_sites = [('betboom', 'BetBoom'), ('upgrader', 'Upgrader'), ('caser', 'Caser')]
        group_buttons = []
        for key, label in group_sites:
            enabled = admin.bot.store.get(f'group_delivery:{key}', '0') == '1'
            mixed = key == 'caser' and admin.bot.store.get('group_delivery:caser_wheel', str(int(enabled))) != str(int(enabled))
            group_buttons.append(b(('◐ ' if mixed else '✅ ' if enabled else '🚫 ') + label, f'group:{key}'))
        text = ('⚙️ <b>Настройки</b>\n\n'
                'Переключатели ниже управляют только общей группой.\n'
                'Личные подписки пользователей сохраняются независимо.\n\n'
                '✅ В группе   ·   🚫 Только личная рассылка\n◐ Разные правила. Кнопка Caser меняет колёса и билеты вместе.')
        rows = [[b(('' if compact else '✓ ')+'Подробно','view:0'),b(('✓ ' if compact else '')+'Кратко','view:1')],
                group_buttons,
                [b('🔔 Мои подписки','subscriptions')]]
    refresh = f'brand:{brand}:{page}' if brand in GROUPS else screen
    footer = [b('‹ Меню','home')] if screen != 'home' else []
    footer.append(dict(b('↻ Обновить',refresh), style='primary'))
    rows.append(footer)
    return text + now.strftime('\n\n<i>Обновлено в %H:%M:%S МСК</i>'), rows
