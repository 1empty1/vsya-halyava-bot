"""Read public streamer giveaways. Regular hourly draws share their ID sequence."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape
import logging
import time

import aiohttp

from bandwidth import traffic
from feed import anchor

log = logging.getLogger('harrydropper')
API = 'https://harrydropper.io/api/raffles'
# Last confirmed streamer ID before this feature was enabled. Never replay the archive.
BASELINE = 1887
INTERVAL = 30
WINDOW = 4
OVERLAP = 16
MSK = timezone(timedelta(hours=3))


class SiteError(Exception):
    def __init__(self, reason, delay=0):
        super().__init__(reason)
        self.delay = delay


def enable_owner_once(store, owners):
    """Apply the requested personal subscription once. Respect /stop and later opt-outs."""
    if len(owners) != 1:
        return False
    owner, = owners
    with store.db as db:
        if not db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('hd_private_v1','1')").rowcount:
            return False
        return bool(db.execute("""INSERT OR IGNORE INTO preferences(user_id,category)
            SELECT id,'harrydropper' FROM users WHERE id=? AND id>0 AND active=1 AND banned=0""",
                               (owner,)).rowcount)


def requires_deposit(row):
    """Only the site's explicit condition and a positive threshold permit fan-out."""
    if row.get('condition') != 'deposit':
        return False
    try:
        amount = Decimal(str(row.get('depositThreshold')))
        return amount.is_finite() and amount > 0
    except InvalidOperation:
        return False


def delivery_rule(row):
    if requires_deposit(row):
        return 'harry_deposit'
    if row.get('condition') in ('registration', 'free'):
        return 'harry_free'
    return 'harry_unknown'


def condition_text(row):
    if requires_deposit(row):
        return '💳 Мин. пополнение · ' + escape(str(row['depositThreshold'])) + ' ₽'
    if row.get('condition') == 'registration':
        return '🆕 Без депозита · нужна регистрация'
    if row.get('condition') == 'free':
        return '🆓 Без депозита'
    return 'ℹ️ Проверь условия на сайте'


def message(row):
    code = row['id']
    name = (row.get('organizer') or {}).get('name') or 'Не указан'
    prize = row.get('prize') or {}
    def label(value):
        return escape(' '.join(str(value).split())[:160])
    lines = ['🎁 <b>HarryDropper · Розыгрыш</b>', f'№{code} · {label(name)}', '',
             '🏆 <b>' + label(prize.get('name') or 'Приз не указан') + '</b>']
    if prize.get('price') is not None:
        lines.append('💰 Оценка на сайте · ' + label(prize['price']))
    if row.get('participantsCount') is not None:
        lines.append('👥 Участников · ' + label(row['participantsCount']))
    lines.append(condition_text(row))
    if row.get('endMode') == 'manual':
        lines.append('🎙 Итоги подведёт стример')
    if row.get('endsAt'):
        try:
            end = datetime.fromisoformat(row['endsAt']).astimezone(MSK)
            lines.append('⏰ Срок · ' + end.strftime('%d.%m.%Y %H:%M МСК'))
        except (TypeError, ValueError):
            pass
    url = f'https://harrydropper.io/giveaway/{code}'
    return '\n'.join(lines) + '\n\n' + anchor('Открыть розыгрыш →', url)


class HarryMonitor:
    def __init__(self, db, session, outbox, persist, status):
        self.db, self.session, self.outbox, self.persist = db, session, outbox, persist
        self.status = status
        self.next_anchor = 0
        self.anchor = BASELINE
        self.rotation = 0
        self.dirty = False
        self.summary = status['harrydropper'] = dict(
            route='configured', queued=0, errors=0, harry_deposit=0, harry_free=0, harry_unknown=0)

    def init(self):
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS harry_monitor(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), cursor INTEGER NOT NULL)""")
            self.db.execute('INSERT OR IGNORE INTO harry_monitor VALUES(1,?)', (BASELINE,))
        self.cursor = self.db.execute('SELECT cursor FROM harry_monitor WHERE singleton=1').fetchone()[0]

    async def get(self, code=None):
        url = API if code is None else f'{API}/giveaway/{code}'
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=8),
                                    allow_redirects=False, headers={'Accept':'application/json'}) as resp:
            if resp.status == 429:
                wait = resp.headers.get('Retry-After', '')
                raise SiteError('HTTP 429', max(60, int(wait) if wait.isdigit() else 60))
            if resp.status not in (200, 404):
                raise SiteError(f'HTTP {resp.status}', 300 if resp.status == 403 else 0)
            payload = await resp.json()
            if not isinstance(payload, dict):
                raise SiteError('Invalid response')
            if (code is not None and resp.status == 404 and
                    payload.get('error') == 'raffle_not_found'):
                return None
            data = payload.get('data')
            if resp.status != 200 or payload.get('status') is not True or not isinstance(data, dict):
                raise SiteError('Unexpected response')
            if code is None:
                ids = [r['id'] for r in data.get('raffles') or []
                       if isinstance(r, dict) and type(r.get('id')) is int and r['id'] > 0]
                if not ids:
                    raise SiteError('No regular draws')
                return max(ids)
            row = data.get('raffle')
            if not isinstance(row, dict) or row.get('id') != code or not row.get('status'):
                raise SiteError('Wrong giveaway')
            return row

    def routed(self, code, rule):
        self.dirty = True
        self.summary['queued'] += 1
        self.summary[rule] += 1
        log.info('HarryDropper #%s rule=%s', code, rule)

    async def check_links(self):
        """Validate chat and YouTube links without blocking their readers."""
        rows = self.db.execute(
            'SELECT code,body,attempts FROM harry_checks WHERE due<=? ORDER BY due,rowid LIMIT 4',
            (time.time(),)).fetchall()
        for i, (code, body, attempts) in enumerate(rows):
            if i:
                await asyncio.sleep(.35)
            try:
                row = await self.get(int(code))
            except (SiteError, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                if getattr(exc, 'delay', 0):
                    raise
                row = None
                log.warning('HarryDropper #%s condition check failed: %s', code, type(exc).__name__)
            if row is None and attempts < 2:
                with self.db:
                    self.db.execute('UPDATE harry_checks SET attempts=attempts+1,due=? WHERE code=?',
                                    (time.time() + 30 * (attempts+1), code))
                self.dirty = True
                continue
            with self.db:
                if row is None or row['status'] == 'active':
                    rule = delivery_rule(row or {})
                    text = body + '\n\n' + condition_text(row or {})
                    self.outbox.route_harry(self.db, code, text, rule=rule)
                    self.routed(code, rule)
                self.db.execute('DELETE FROM harry_checks WHERE code=?', (code,))
            self.dirty = True
        pending = self.db.execute('SELECT count(*) FROM harry_checks').fetchone()[0]
        self.summary['pending_links'] = pending
        return len(rows) == 4 and pending > 0

    async def check_once(self):
        if not hasattr(self, 'cursor'):
            self.init()
        more_links = await self.check_links()
        if getattr(self, 'controls', None) and self.controls.paused('harrydropper'):
            return more_links
        if time.monotonic() >= self.next_anchor:
            try:
                self.anchor = max(self.anchor, await self.get())
                self.next_anchor = time.monotonic() + 300
            except SiteError as exc:
                if exc.delay:
                    raise
                log.warning('HarryDropper regular list unavailable: %s', exc)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning('HarryDropper regular list unavailable: %s', type(exc).__name__)

        # A missing number is common. Recheck holes behind the head and peek
        # beyond the hot window, even when the hourly list has not advanced.
        head = self.cursor
        width = WINDOW if traffic.factor == 1 else 2
        end = min(head + 32, max(head, self.anchor) + width)
        ids = list(range(head + 1, end + 1))
        if end == head + width:
            ids.append(end + 1 + self.rotation % OVERLAP)
        back = head - self.rotation % OVERLAP
        if back > BASELINE:
            ids.append(back)
        self.rotation += 1
        for i, code in enumerate(ids):
            if i:
                await asyncio.sleep(.35)
            row = await self.get(code)
            if row and row['status'] == 'active' and not self.db.execute(
                    "SELECT 1 FROM yt_raffles WHERE site='harrydropper' AND code=?",
                    (str(code),)).fetchone():
                name = (row.get('organizer') or {}).get('name') or 'HarryDropper'
                rule = delivery_rule(row)
                if self.outbox.harry_site(self.db, code, str(name)[:160], message(row), rule=rule):
                    self.routed(code, rule)
            # Advance only after a successful lookup and handoff. A 404 alone
            # cannot advance the cursor past the known sequence.
            if code > self.cursor and (row or code <= self.anchor):
                with self.db:
                    self.db.execute('UPDATE harry_monitor SET cursor=? WHERE singleton=1', (code,))
                self.cursor = code
                self.dirty = True
        if self.dirty:
            await self.persist()
            self.dirty = False
        if not self.summary.get('checked_at') or self.summary.get('last_error'):
            log.info('HarryDropper polling ready cursor=%s route=private', self.cursor)
        self.summary.update(checked_at=int(time.time()), cursor=self.cursor, anchor=self.anchor,
                            last_error=None, checked_ids=len(ids))
        return more_links or self.cursor < self.anchor

    async def run(self):
        failures = 0
        while True:
            if getattr(self, 'controls', None):
                self.controls.wake['harrydropper'] = self.outbox.harry_wake
            self.outbox.harry_wake.clear()
            try:
                catchup = await self.check_once()
                failures = 0
                delay = 1 if catchup else (self.controls.interval('harrydropper')
                                          if getattr(self, 'controls', None) else INTERVAL)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                delay = max(getattr(exc, 'delay', 0), min(300, 10 * 2**min(failures-1, 5)))
                reason = str(exc) if isinstance(exc, SiteError) else type(exc).__name__
                self.summary.update(last_error=reason, errors=self.summary['errors']+1)
                log.warning('HarryDropper retry in %ss: %s', delay, reason)
            if failures or catchup:
                await asyncio.sleep(delay)
            else:
                try:
                    await asyncio.wait_for(self.outbox.harry_wake.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
