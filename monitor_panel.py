"""Owner views for site polling and delivery. No network calls in view rendering."""
import re
import time
from datetime import datetime, timedelta
from html import escape

from referral_poller import CASER_PUBLIC_BASE, RETIRED_CASER, ReferralPoller, parse_target_url
from scanner_stats import MSK, summary

FILTERS = {'all': 'Все', 'errors': 'Ошибки', 'paused': 'На паузе', 'active': 'Активные'}
REASONS = {
    'HTTP 404': '404 · страница не найдена',
    'HTTP 403': '403 · доступ запрещён',
    'HTTP 429': '429 · лимит запросов',
    'Timeout': 'Нет ответа вовремя',
    'Invalid Caser wheel state': 'Нет данных о колесе',
    'Invalid Caser wheel raffle': 'Неверные поля розыгрыша',
    'JSONDecodeError': 'Сайт вернул не JSON',
    'Empty JSON': 'Пустой ответ',
}


def reason(value):
    if value in REASONS:
        return REASONS[value]
    if re.fullmatch(r'HTTP \d{3}|[A-Za-z]+(?:Error|Exception)', value or ''):
        return value
    return 'Неизвестная ошибка'


def available(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='referral_targets'").fetchone()


def wheel_rows(db):
    if not available(db):
        return []
    return db.execute("""SELECT id,slug,enabled,fail_count,last_error,last_checked FROM referral_targets
        WHERE site='caser' AND kind='wheel' ORDER BY slug""").fetchall()


def wheel_view(db, report, button, mode='all', page=0, selected=None):
    b = button
    rows = wheel_rows(db)
    active = report.get('active', {})
    buttons = []
    if not available(db):
        return '🎡 База проверок ещё не готова.', [[b('‹ Меню', 'home'), b('↻ Обновить', 'wheels:all:0')]]
    if selected is not None:
        row = next((r for r in rows if r['id'] == selected), None)
        if row:
            slug = row['slug']
            state = 'Проверки включены' if row['enabled'] else 'На паузе'
            checked = '—'
            if row['last_checked']:
                try:
                    stamp = datetime.strptime(row['last_checked'], '%Y-%m-%d %H:%M:%S')
                    checked = stamp.astimezone(MSK).strftime('%d.%m %H:%M:%S')
                except ValueError:
                    pass
            lines = [f'🎡 <b>{escape(slug)}</b> · {state}', '',
                     'Последняя проверка МСК · ' + checked]
            if row['fail_count']:
                lines += [reason(row['last_error']), f"Ошибок подряд · {row['fail_count']}"]
            elif slug in active:
                item = active[slug]
                lines += [escape(item['title']), 'Раунд · ' + escape(item['code'])]
            elif report.get('finished_at') and row['last_checked']:
                lines.append('Активного колеса не найдено.')
            if slug.endswith('https') and any(r['slug'] == slug[:-5] for r in rows):
                lines += ['', 'Похоже на склеенные ссылки. В списке также есть ' + escape(slug[:-5]) + '.']
            lines += ['', 'Пауза действует только на обычное колесо. Билетные розыгрыши проверяются отдельно.']
            buttons = [[{'text': 'Открыть Caser ↗', 'url': f'{CASER_PUBLIC_BASE}/{slug}'}],
                       [b('⏸ Приостановить' if row['enabled'] else '▶ Возобновить',
                          f"wheelset:{selected}:{int(not row['enabled'])}")],
                       [b('‹ К списку', f'wheels:{mode}:{page}'), b('⌂ Меню', 'home')]]
            return '\n'.join(lines), buttons
    enabled = [r for r in rows if r['enabled']]
    groups = {'all': rows, 'paused': [r for r in rows if not r['enabled']],
              'errors': [r for r in enabled if r['fail_count']],
              'active': [r for r in enabled if r['slug'] in active and not r['fail_count']]}
    result = groups[mode]
    pages = max(1, (len(result) + 7) // 8)
    page = min(page, pages-1)
    lines = ['🎡 <b>Caser · обычные колёса</b>', f'Под наблюдением · {len(enabled)}']
    if report.get('finished_at'):
        stamp = datetime.fromtimestamp(report['finished_at'], MSK).strftime('%d.%m %H:%M')
        lines.append(f"Последний цикл · {stamp} МСК · {report['seconds']} с")
    else:
        lines.append('Жду первый полный цикл после запуска.')
    if report.get('running'):
        lines.append(f"Проверка Caser · {report['checked']} / {report['total']}")
    if report.get('cycle_error'):
        lines.append('⚠️ Цикл прерван · ' + reason(report['cycle_error']))
    if mode == 'errors':
        lines += ['', 'Число после × показывает, сколько проверок подряд не прошли.']
    filters = [b(('✓ ' if k == mode else '') + f'{label} · {len(groups[k])}', f'wheels:{k}:0')
               for k, label in FILTERS.items()]
    buttons += [filters[:2], filters[2:]]
    lines.append('')
    picks = []
    for index, row in enumerate(result[page*8:page*8+8], 1):
        slug = row['slug']
        if not row['enabled']:
            detail = 'пауза'
        elif row['fail_count']:
            detail = f"{reason(row['last_error'])} ×{row['fail_count']}"
        elif slug in active:
            detail = escape(active[slug]['title'][:85])
        elif not row['last_checked'] or not report.get('finished_at'):
            detail = 'ожидание'
        else:
            detail = 'нет активного колеса'
        lines.append(f'{index}. <b>{escape(slug)}</b> · {detail}')
        picks.append(b(str(index), f"wheel:{row['id']}:{mode}:{page}"))
    if picks:
        lines.append('\nНажми номер, чтобы открыть карточку.')
        buttons.extend(picks[i:i+4] for i in range(0,len(picks),4))
    if not result:
        lines.append('В этом разделе пока пусто.')
    nav = []
    if page:
        nav.append(b('‹', f'wheels:{mode}:{page-1}'))
    nav.append(b(f'↻ {page+1} / {pages}', f'wheels:{mode}:{page}'))
    if page+1 < pages:
        nav.append(b('›', f'wheels:{mode}:{page+1}'))
    buttons += [nav, [b('＋ Профиль', 'caseradd'), b('🔍 Поиск', 'find'), b('⌂ Меню', 'home')]]
    return '\n'.join(lines), buttons


def add_profile(db, value):
    if not available(db):
        return 'Сканер ещё запускается.'
    if not re.fullmatch(r'(?:https://)?raffles\.caser\.(?:new|gg|one)/[a-z0-9_-]{2,80}(?:/r/[a-z0-9_-]{3,64})?/?(?:\?[^\s]*)?', value, re.I):
        return 'Нужна ссылка на профиль или розыгрыш Caser.'
    target = parse_target_url(value)
    if not target or target.site != 'caser':
        return 'Не удалось прочитать ссылку.'
    profile = parse_target_url(f'{CASER_PUBLIC_BASE}/{target.slug}')
    if db.execute("SELECT 1 FROM referral_targets WHERE site='caser' AND kind='wheel' AND slug=?",
                  (target.slug,)).fetchone():
        return 'Профиль уже в списке · ' + target.slug
    with db:
        if profile.slug in RETIRED_CASER:
            db.execute('UPDATE caser_retired SET restored=1 WHERE slug=?', (profile.slug,))
        ReferralPoller._insert_target(db, profile, seeded=True)
    return f'Добавлен {target.slug}. Первая проверка колеса и билетов пройдёт без рассылки.'


def search(admin, db, value):
    b = admin.button
    term = value.strip().lstrip('@#').lower()
    if not term or len(term) > 80:
        return 'Укажи имя или ID длиной до 80 символов.', [[b('🔍 Поиск', 'find')]]
    matches = []
    for uid, name, display in admin.db.execute("""SELECT id,username,display_name FROM users
            WHERE instr(lower(username),?) OR instr(cast(id AS TEXT),?)
            ORDER BY id LIMIT 8""", (term, term)):
        matches.append([b('👤 ' + (name or display or str(uid))[:40], f'user:{uid}:0')])
    if db:
        for platform, name, key in db.execute("""SELECT platform,name,rowid FROM channels
                WHERE platform IN ('TWITCH','TELEGRAM') AND instr(lower(name),?)
                ORDER BY name LIMIT 8""", (term,)):
            kind = 'tg' if platform == 'TELEGRAM' else 'tw'
            matches.append([b(f'{platform} · {name[:40]}', f'pick:{kind}:{key}:0')])
    for row in [r for r in wheel_rows(db) if term in r['slug']][:8]:
        matches.append([b('🎡 ' + row['slug'], f"wheel:{row['id']}:all:0")])
    text = '🔍 До 8 совпадений на раздел. Для канала откроется подтверждение удаления.' if matches else 'Совпадений нет.'
    return text, matches + [[b('Новый поиск', 'find'), b('‹ Меню', 'home')]]


def weekly(db, today):
    lines = ['📈 <b>7 дней · МСК</b>', 'Дата    ·    Коды    ·    Розыгрыши    ·    Повторы', '']
    counts = [0, 0, 0]
    for i in range(7):
        day = today - timedelta(days=i)
        data = summary(db, day)
        values = [sum(data.get(k, {}).values()) for k in ('promo', 'raffle', 'repeat')] if data is not None else []
        counts = [x+y for x,y in zip(counts,values)] if values else counts
        lines.append(day.strftime('%d.%m') + '    ·    ' + ('    ·    '.join(map(str, values)) or 'нет данных'))
    lines += ['', '<b>За доступные дни</b> · ' + ' / '.join(map(str, counts)),
              'Сегодняшний день ещё идёт. Находки с сайтов учитываются с обновления.']
    return '\n'.join(lines)


def audience(db):
    from bot import CATEGORIES
    counts = dict(db.execute("""SELECT p.category,count(*) FROM preferences p JOIN users u ON u.id=p.user_id
                                WHERE u.active=1 AND u.banned=0 GROUP BY p.category"""))
    total, active, blocked = db.execute("""SELECT count(*),count(*) FILTER(WHERE active=1 AND banned=0
            AND EXISTS(SELECT 1 FROM preferences WHERE user_id=users.id)),count(*) FILTER(WHERE banned=1) FROM users""").fetchone()
    return '\n'.join(['👥 <b>Подписчики</b>', f'Всего · {total}   С подписками · {active}   В бане · {blocked}', '',
                      'Один человек может выбрать несколько категорий.', ''] +
                     [f'{label} · {counts.get(key, 0)}' for key, label in CATEGORIES.items()])


def delivery(db, status):
    now = time.time()
    by_state = dict(db.execute('SELECT state,count(*) FROM deliveries WHERE queued_at>=? GROUP BY state',
                               (now - 86400,)))
    pending, retries, oldest = db.execute("""SELECT count(*),count(*) FILTER(WHERE attempts>0),min(queued_at)
                                            FROM deliveries WHERE state='pending'""").fetchone()
    age = f'{max(0,int(now-oldest))} с' if oldest else '—'
    return '\n'.join(['📬 <b>Личная рассылка · за 24 часа</b>', 'По времени постановки в очередь, отдельно для каждого получателя.',
                      '', f"Отправлено · {by_state.get('sent',0)}", f"Ошибки · {by_state.get('failed',0)}",
                      f"Отменено · {by_state.get('cancelled',0)}", f"Ожидают · {by_state.get('pending',0)}",
                      '', '<b>Вся очередь сейчас</b>', f'Личные · {pending}   Из них повторных · {retries}',
                      f'Старейшее ожидание · {age}', f"Группа · {status.get('group_pending','—')}"])


def failures(db, b, page):
    if not available(db):
        return 'Сканер запускается.', [[b('‹ Сайты', 'sites')]]
    total = db.execute('SELECT count(*) FROM referral_targets WHERE enabled=1 AND fail_count>0').fetchone()[0]
    pages = max(1, (total+9)//10)
    page = min(page, pages-1)
    items = db.execute("""SELECT site,kind,target_key,last_error,fail_count FROM referral_targets
                          WHERE enabled=1 AND fail_count>0 ORDER BY site,kind,fail_count DESC,id
                          LIMIT 10 OFFSET ?""", (page*10,))
    names = {'profile':'профиль', 'wheel':'колесо', 'raffle':'розыгрыш'}
    lines = [f'⚠️ <b>Ошибки проверок · {total}</b>', 'Один профиль может иметь несколько адресов.', '']
    for site, kind, key, error, count in items:
        lines.append(f'<b>{escape(site)} · {names.get(kind,"адрес")}</b> · {escape(key[:85])}')
        lines.append(f'{reason(error)} ×{count}')
    if not total:
        lines.append('Ошибок по проверенным адресам нет.')
    nav = []
    if page:
        nav.append(b('‹', f'failures:{page-1}'))
    nav.append(b(f'↻ {page+1} / {pages}', f'failures:{page}'))
    if page+1 < pages:
        nav.append(b('›', f'failures:{page+1}'))
    return '\n'.join(lines), [nav, [b('‹ Сайты','sites'), b('⌂ Меню','home')]]
