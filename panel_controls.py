"""Scanner settings shared by the native Telegram menu and the Mini App."""
import asyncio
import json
import time

from partner_catalog import BRANDS
from promo_ocr import OCR_CHANNELS

INTERVALS = {'upgrader': (45, 90, 180, 300, 600, 900, 1800),
             'caser': (180, 300, 600, 900, 1800),
             'cs2gold': (30, 60, 120, 300), 'harrydropper': (30, 60, 120, 300)}
OPTIONS = {'ocr_seconds': (8, 6, 4), 'ocr_retry': (True, False),
           'economy': (True, False), 'alerts': (False, True), 'threshold': (5, 3, 8, 10)}
GROUPS = {'caser', 'caser_wheel', 'upgrader', 'betboom', 'magicdrop', 'magic_raffle',
          'dogdrop', '100skins', 'jabka'}


def group_on(store, key):
    if key == 'harrydropper':
        return False
    if key == 'caser_wheel':
        default = store.get('group_delivery:caser')
    else:
        default = '0' if key in ('upgrader', 'betboom', 'caser') else '1'
    return store.get('group_delivery:' + key, default) == '1'


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS source_control(
            channel_id INTEGER PRIMARY KEY, sites TEXT, paused INTEGER DEFAULT 0, ocr INTEGER);
        CREATE TRIGGER IF NOT EXISTS remove_source_control AFTER DELETE ON channels
            BEGIN DELETE FROM source_control WHERE channel_id=OLD.id; END;
    """)


def checked_sites(values):
    if not isinstance(values, list) or not all(isinstance(v, str) and v in BRANDS for v in values):
        raise ValueError('Неизвестный сайт')
    return sorted(set(values))


def save_sites(db, channel_id, sites):
    value = None if sites is None else ' '.join(checked_sites(sites))
    db.execute("""INSERT INTO source_control(channel_id,sites) VALUES (?,?)
        ON CONFLICT(channel_id) DO UPDATE SET sites=excluded.sites""", (channel_id, value))


def ocr_names(db):
    names = set(OCR_CHANNELS)
    if db and db.execute("SELECT 1 FROM sqlite_master WHERE name='source_control'").fetchone():
        for name, paused, enabled in db.execute("""SELECT name, paused, ocr FROM channels
                JOIN source_control ON channel_id=channels.id WHERE platform='TELEGRAM'"""):
            key = name.strip().lower().rstrip('/').split('/')[-1].lstrip('@')
            if paused or enabled == 0:
                names.discard(key)
            elif enabled:
                names.add(key)
    return names


class Controls:
    """One wake signal per existing polling loop. Never launch a second poll."""
    def __init__(self, store):
        self.store = store
        self.settings = {k: v[0] for k, v in OPTIONS.items()}
        self.settings.update(json.loads(store.get('panel:settings', '{}')))
        self.wake = {k: asyncio.Event() for k in INTERVALS}
        self.last_request = {}
        self.defaults = {}
        self.active_twitch = set()
        self.paused_telegram = set()
        self.ocr = set(OCR_CHANNELS)

    def refresh(self, db):
        self.ocr = ocr_names(db)
        self.paused_telegram = {name.strip().lower().rstrip('/').split('/')[-1].lstrip('@')
                                for name, in db.execute("""SELECT name FROM channels JOIN source_control
                                ON channel_id=channels.id WHERE platform='TELEGRAM' AND paused=1""")}
        self.active_twitch = {name.strip().lower().lstrip('#@') for name, in db.execute(
            """SELECT name FROM channels LEFT JOIN source_control ON channel_id=channels.id
               WHERE platform='TWITCH' AND coalesce(paused,0)=0""")}

    def save(self, key, value):
        self.settings[key] = value
        self.store.set('panel:settings', json.dumps(self.settings))

    def interval(self, key):
        return self.settings.get('interval:' + key, self.defaults.get(key, INTERVALS[key][0]))

    def paused(self, key):
        return self.settings.get('pause:' + key, False)

    async def ready(self, key):
        while self.paused(key):
            self.wake[key].clear()
            await self.wake[key].wait()
        self.wake[key].clear()

    def request(self, key):
        now = time.monotonic()
        if self.paused(key) or now - self.last_request.get(key, -1000) < 30:
            raise ValueError('Проверка на паузе или уже запрошена. Повтори через 30 секунд.')
        self.last_request[key] = now
        self.wake[key].set()

    async def sleep(self, key, delay):
        try:
            await asyncio.wait_for(self.wake[key].wait(), max(1, delay))
        except asyncio.TimeoutError:
            pass
