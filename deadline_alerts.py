"""Owner-only reminders from the existing profile polls. All amounts are in RUB."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from html import escape
import json
import logging
import re
import time

log = logging.getLogger('scanner.deadlines')
MSK = timezone(timedelta(hours=3))
DEFAULTS = dict(enabled=True, upgrader=True, caser=True, auction=True, tickets=True,
                random=True, wheel=True, hidden=True, minimum=500, minutes=30,
                auction_pct=150, tickets_pct=50, wheel_pct=50)
LIMITS = dict(minimum=(0, 100000000), minutes=(1, 180), auction_pct=(1, 1000),
              tickets_pct=(1, 1000), wheel_pct=(1, 1000))
LABELS = dict(auction='Аукцион', tickets='Билеты', random='Рулетка с билетами',
              wheel='Колесо с равными шансами')


def valid(settings):
    if not isinstance(settings, dict) or settings.keys() != DEFAULTS.keys():
        return False
    return all(type(v) is type(DEFAULTS[k]) and
               (k not in LIMITS or LIMITS[k][0] <= v <= LIMITS[k][1])
               for k, v in settings.items())


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp.timestamp() if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def number(value):
    try:
        result = Decimal(str(value))
        if result.is_finite() and 0 <= result <= 10**15:
            return result
    except InvalidOperation:
        pass
    raise ValueError('Missing or invalid amount')


def count(value):
    result = number(value)
    if int(result) != result:
        raise ValueError('Invalid count')
    return int(result)


def total_prize(item):
    prizes = item.get('prizes') or item.get('skins')
    if isinstance(prizes, list):
        return sum(number((p.get('skin') or p).get('price')) for p in prizes)
    # Both sites use count for successive copies of the displayed skin.
    return number((item.get('skin') or item).get('price')) * count((item.get('prize') or {}).get('count', 1))


def money(value):
    return f'{value:,.2f}'.rstrip('0').rstrip('.').replace(',', ' ').replace('.', ',') + ' ₽'


def metric(kind, item, people):
    if kind == 'auction':
        value = number(item['_highest']) if people else Decimal(0)
        return value, 'Максимальная ставка · ' + money(value)
    if kind == 'wheel':
        unit = number(item.get('min_deposit'))
        size = people
        label = 'Участники × мин. депозит'
    else:
        unit = number(item.get('ticket_price', item.get('ticket')))
        size = count(item.get('tickets_total', item.get('sold')))
        label = 'Выдано билетов'
    if not unit:
        raise ValueError('Missing unit price')
    return unit * size, f'{label} · {size} × {money(unit)} = {money(unit * size)}'


def with_leader(item, payload):
    """Keep only the aggregate. A missing/truncated ranking is not a zero bid."""
    rows = payload.get('people', payload.get('entries'))
    if item.get('type') != 'auction' or not isinstance(rows, list):
        return item
    try:
        n = count(item.get('participants', item.get('users')))
        if len(rows) == n == count(payload.get('people_total', n)) and n:
            return dict(item, _highest=str(max(number(x.get('amount')) for x in rows)))
    except (ValueError, AttributeError):
        pass
    return item


class DeadlineWatch:
    def __init__(self, db, controls, enqueue, report):
        self.db, self.controls, self.enqueue = db, controls, enqueue
        self.stats = report['deadlines'] = dict(observed=0, queued=0, rejected=0, old=0,
                                               incomplete=0, errors=0, details=0)
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS deadline_watch(
                site TEXT, identity TEXT, first_end REAL, decision TEXT,
                PRIMARY KEY(site,identity))""")

    def options(self):
        return self.controls.settings.get('deadlines', DEFAULTS)

    def remember(self, site, identity, end, hidden, seeded, now):
        db = self.db
        row = db.execute('SELECT first_end,decision FROM deadline_watch WHERE site=? AND identity=?',
                         (site, identity)).fetchone()
        if row:
            first, decision = row
            if decision:
                return False
        else:
            # The ordinary publication flag does NOT mean a reminder was sent.
            old = db.execute('SELECT payload FROM referral_seen WHERE site=? AND identity=?',
                             (site, identity)).fetchone()
            try:
                prior = json.loads(old[0]) if old and old[0] else {}
            except (ValueError, TypeError):
                prior = {}
            first = timestamp(prior.get('ends_at'))
            self.stats['observed'] += 1
            # At installation, an already ticking hidden half hour with no
            # trustworthy history could be a repeat. Never import that backlog.
            if hidden and end and end <= now + 1800 and (seeded or old) and not first:
                self.finish(site, identity, end, 'old')
                return False
        if first and (now >= first or (end and end - first >= 1795)):
            self.finish(site, identity, first, 'old')
            return False
        if not row or (end and (first is None or end < first)):
            earliest = min(first, end) if first and end else first or end
            self.finish(site, identity, earliest, None)
        return True

    def finish(self, site, identity, end, decision):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO deadline_watch VALUES(?,?,?,?)',
                            (site, identity, end, decision))
        if decision:
            self.stats[decision] += 1

    async def check(self, target, slug, item, seeded, detail):
        site = target.site
        code = str(item.get('code') or '').upper()
        if not re.fullmatch(r'[A-Z0-9_-]{3,64}', code):
            return
        slug = str(slug or target.slug or '').lower()
        if site == 'caser' and not re.fullmatch(r'[a-z0-9_-]{2,80}', slug):
            return
        wheel = target.kind == 'wheel'
        kind = 'wheel' if wheel else item.get('type')
        if kind not in LABELS or item.get('status') not in ('active', 'open', 'running') or item.get('free'):
            return
        if item.get('paused') or item.get('closing') or item.get('drawn_at') or item.get('cancel'):
            return
        if (item.get('prize') or {}).get('index', 1) != 1:
            return
        identity = code if site == 'upgrader' else ('wheel/' if wheel else '') + slug + '/' + code
        end = timestamp(item.get('ends_at'))
        hidden = bool(item.get('open_ended'))
        now = time.time()
        if not self.remember(site, identity, end, hidden, seeded, now) or not end:
            return
        cfg = self.options()
        if not (cfg['enabled'] and cfg[site] and cfg[kind] and (cfg['hidden'] or not hidden)):
            return
        if not 0 < end - now <= cfg['minutes'] * 60:
            return
        try:
            price = total_prize(item)
            if not price:
                raise ValueError('Missing prize')
            if price < cfg['minimum']:
                self.finish(site, identity, end, 'rejected')
                return
            people = count(item.get('participants', item.get('users')))
            if kind == 'auction' and people and '_highest' not in item:
                self.stats['details'] += 1
                fresh = await detail(site, slug, code)
                if (fresh.get('code') != code or fresh.get('type') != kind or
                        fresh.get('status') != 'active' or fresh.get('closing') or
                        fresh.get('paused') or fresh.get('cancel') or fresh.get('drawn_at') or
                        timestamp(fresh.get('ends_at')) != end or cfg != self.options()):
                    return
                item = fresh
                people = count(item.get('participants', item.get('users')))
                price = total_prize(item)
                if not price:
                    raise ValueError('Missing prize')
            value, label = metric(kind, item, people)
        except (KeyError, ValueError, TypeError):
            self.stats['incomplete'] += 1
            return
        pct = cfg[('tickets' if kind == 'random' else kind) + '_pct']
        if price < cfg['minimum'] or value * 100 > price * pct:
            self.finish(site, identity, end, 'rejected')
            return
        if end <= time.time() or self.controls.paused(site):
            return
        name = 'Upgrader' if site == 'upgrader' else 'Caser'
        url = (f'https://raffles.upgrader.vip/r/{code}' if site == 'upgrader' else
               f'https://raffles.caser.new/{slug}' + ('' if wheel else '/r/' + code))
        mode = 'Скрытый таймер' if hidden else ('Дедлайн организатора' if item.get('finish_mode') == 'manual'
                                                else 'Таймер')
        skin = item.get('skin') or item
        title = skin.get('full') or skin.get('name') or item.get('title') or code
        quantity = (item.get('prize') or {}).get('count', 1)
        prefix = f'{quantity} × ' if quantity != 1 else ''
        promo = item.get('promo')
        body = (f'⏳ <b>{name} · {LABELS[kind]}</b>\n\n'
                f'{prefix}{escape(str(title)[:160])}\nПризовой фонд · <b>{money(price)}</b>\n'
                f'{label}\nДоля от фонда · {value * 100 / price:.1f}% из {pct}%\n'
                f'Участников · {people}\n\nАвтор · {escape(slug or "не указан")}')
        if promo:
            body += f'\nПромокод · <code>{escape(str(promo)[:80])}</code>'
        body += (f'\n{mode} · <b>{datetime.fromtimestamp(end, MSK):%d.%m в %H:%M} МСК</b>'
                 f'\n\n<a href="{url}">Перейти к розыгрышу →</a>')
        if self.enqueue(f'deadline:{site}:{identity}', body, end):
            self.finish(site, identity, end, 'queued')
            log.info('Deadline queued site=%s code=%s remaining=%ds', site, code, end-time.time())
        else:
            self.stats['errors'] += 1
            log.warning('Deadline owner queue unavailable site=%s', site)
