"""Bounded operational metadata. Never keep Telegram message bodies in the UI log."""
from collections import OrderedDict, deque
import asyncio
from datetime import datetime, timedelta
import json
import logging
import re
from statistics import median
import time

from scanner_stats import MSK

log = logging.getLogger('panel')
LINK = re.compile(r'https://(?:t\.me/(?:c/\d+|\w+)/\d+|(?:raffles\.(?:caser|upgrader)\.[a-z]+|'
                  r'harrydropper\.io|cs2\.gold|magic-drop\.win|dogdrop\.io|twitch\.tv|www\.youtube\.com)'
                  r'/[a-zA-Z0-9_/?=.-]+)')
NAMES = ('MagicDrop', 'Jabka', 'BetBoom', 'Upgrader', 'Caser', 'HarryDropper', '100Skins',
         'DogDrop', 'CS2Gold', 'DAST')


class Journal:
    def __init__(self, app):
        self.app = app
        self.events = deque(maxlen=400)
        self.incoming = OrderedDict()
        self.promo_timings = OrderedDict()
        self.last_alert = 0
        self.dirty = False
        self.alert_task = None

    def restore(self, store):
        self.events.extend(json.loads(store.get('panel:events', '[]')))

    def flush(self, store):
        if self.dirty:
            store.set('panel:events', json.dumps(list(self.events), ensure_ascii=False))
            self.dirty = False

    def received(self, origin, start, age):
        if origin:
            previous = self.incoming.get(origin)
            if previous and age is not None and previous[1] is not None:
                # A late push for the same version must not overwrite the faster arrival.
                if abs((start - age) - (previous[0] - previous[1])) < .5 and previous[0] <= start:
                    return
            self.incoming[origin] = (start, age)
            if len(self.incoming) > 1000:
                self.incoming.popitem(last=False)

    def queued_promo(self, body, start, age):
        # An edit can arrive while the previous version is in flight. Keep the
        # clock for each outgoing version without storing its text or code.
        if age is not None:
            self.promo_timings[hash(body)] = (start, age)
            if len(self.promo_timings) > 400:
                self.promo_timings.popitem(last=False)

    def promo_timing(self, body):
        return self.promo_timings.get(hash(body))

    def photo(self, username, chat, mid, n, queued, start, sending, published, recovery, error=None):
        source = username or 'c/' + str(chat).removeprefix('-100')
        if not published and not error and n:
            return
        self.record('MagicDrop Telegram https://t.me/' + source + '/' + str(mid),
                    'Группа' if published else '—',
                    'Ошибка' if error else 'Отправлено' if published else 'Нет кодов',
                    sending, detail=error or f'OCR · кодов {n}', queued=queued,
                    processing=start, recovery=recovery)

    def record(self, body, audience, status, sending=None, detail='', queued=None,
               processing=None, recovery=False):
        # An observability failure must never retry a successful Telegram send.
        try:
            now = time.monotonic()
            links = list(dict.fromkeys(LINK.findall(body)))[:5]
            original = next((link for link in links if link.startswith('https://t.me/')), '')
            source = next((x for x in ('Telegram', 'Twitch', 'YouTube', 'Kick', 'VK') if x in body), 'Сайт')
            first = body.split('\n', 1)[0]
            site = next((x for x in NAMES if x.lower() in first.lower()), 'Розыгрыш')
            if original:
                source = 'Telegram'
            if '🎁 <b>Розыгрыши' in first:
                site = 'Upgrader + Caser'
            kind = 'Промокоды' if 'Промокод' in first or 'расшифрован' in first or queued else 'Розыгрыш'
            if 'колесо' in body.lower():
                kind = 'Колесо'
            event = dict(at=int(time.time()), site=site, source=source, kind=kind, links=links,
                         detail=detail, audience=audience, status=status, stages={})
            stages = event['stages']
            received, age = self.promo_timing(body) or self.incoming.get(original, (None, None))
            if recovery:
                event['detail'] = 'Восстановление · ' + detail
                received = age = None
            if received and age is not None:
                stages['До получения'] = round(max(0, age), 2)
            if received:
                stages['Обработка'] = round(max(0, (queued or sending or now) - received), 2)
            if queued:
                stages['Очередь OCR'] = round(processing - queued, 2)
                stages['Распознавание'] = round((sending or now) - processing, 2)
            if sending:
                stages['Отправка'] = round(now - sending, 2)
                if received and age is not None and status == 'Отправлено':
                    event['seconds'] = round(now - received + max(0, age), 2)
            if (kind == 'Промокоды' and site == 'MagicDrop' and original and audience == 'Группа'
                    and status == 'Отправлено' and queued is None and 'seconds' in event):
                log.info('TG promo confirmed origin=%s elapsed=%.3fs', original.removeprefix('https://t.me/'),
                         event['seconds'])
            self.events.appendleft(event)
            self.dirty = True
            settings = self.app['panel_controls'].settings
            if settings['alerts'] and 'seconds' in event and now - self.last_alert > 900:
                values = [e['seconds'] for e in self.events if 'seconds' in e and e['at'] >= time.time()-900]
                if len(values) >= 3 and median(values) >= settings['threshold']:
                    self.last_alert = now
                    self.alert_task = asyncio.create_task(self.warn(median(values)))
        except Exception:
            log.warning('Panel event unavailable')

    async def warn(self, seconds):
        bot = self.app['bot']
        for uid in bot.admin.owners:
            if bot.store.is_banned(uid):
                continue
            try:
                await bot.api('sendMessage', chat_id=uid,
                              text=f'⚠️ Медиана задержки до группы за 15 минут · {seconds:.1f} с')
            except Exception:
                log.warning('Owner alert unavailable')

    def days(self):
        today = datetime.now(MSK).date()
        by_day = {today-timedelta(days=i): [] for i in range(7)}
        for event in self.events:
            day = datetime.fromtimestamp(event['at'], MSK).date()
            if day in by_day and 'seconds' in event:
                by_day[day].append(event['seconds'])
        return list(by_day.values())
