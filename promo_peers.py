"""Select MagicDrop sources locally and compare identical Telegram post versions."""
import logging
import time
from collections import OrderedDict, Counter

from telethon import types, utils
from telethon.tl.functions.messages import GetPeerDialogsRequest

log = logging.getLogger('scanner.telegram.peers')
BATCH = 24


def candidates(db, cache, configured, paused, history, normalize):
    """Use the existing cache only. A title is evidence only if unique among channels."""
    declared = {normalize(name) for name, sites in db.execute("""
        SELECT name, sites FROM channels JOIN source_control ON channel_id=channels.id
        WHERE platform='TELEGRAM' AND paused=0 AND sites IS NOT NULL""")
        if 'MagicDrop' in sites.split()}
    recent = {}
    for event in history:
        if (event.get('source') == 'Telegram' and event.get('kind') == 'Промокоды'
                and event.get('site') == 'MagicDrop' and not event.get('detail')):
            for url in event.get('links', ()):
                if url.startswith('https://t.me/'):
                    path = url.removeprefix('https://t.me/').split('/')
                    key = '-100'+path[1] if path[0] == 'c' and len(path) > 2 else path[0].lower()
                    recent.setdefault(key, len(recent))
    titles = {}
    for title, in db.execute("""SELECT channel FROM
            (SELECT platform, channel, code FROM promos ORDER BY id DESC LIMIT 2000)
            WHERE platform='TELEGRAM' AND code LIKE 'MD-%' LIMIT 300"""):
        titles.setdefault(title, len(titles))
    channels = [c for c in cache.values() if isinstance(c, types.Channel) and c.broadcast
                and not c.left and not c.min and c.access_hash]
    counts = Counter(c.title for c in channels)
    peers = {}
    for chat in channels:
        keys = {str(utils.get_peer_id(chat)), str(chat.id)}
        if chat.username:
            keys.add(chat.username.lower())
        if not configured.intersection(keys) or paused.intersection(keys):
            continue
        rank = min((recent[k] for k in keys if k in recent), default=None)
        if rank is None and declared.intersection(keys):
            rank = len(recent)
        if rank is None and counts[chat.title] == 1 and chat.title in titles:
            rank = len(recent) + 1 + titles[chat.title]
        if rank is not None:
            peers[chat.id] = (rank, types.InputDialogPeer(utils.get_input_peer(chat)))
    return [peers[k][1] for k in sorted(peers, key=lambda k: peers[k][0])]


class PeerProbe:
    """One RPC per tick, never a request per channel. No publication during calibration."""
    def __init__(self, load, stats, *, shadow_only=False):
        self.load = load
        self.stats = stats
        self.shadow_only = shadow_only
        self.refresh_at = self.resume_at = self.offset = self.valid = 0
        self.deadline = None
        self.partial = 0
        self.trial_pairs = self.trial_wins = self.trial_promos = 0
        self.peers = []
        self.selected = set()
        self.seen = OrderedDict()
        self.live = False
        self.stats.update(mode='warming', eligible=0, selected=0, paired=0, wins=0,
                          promo_pairs=0, promo_wins=0, peer_ok=0, partial=0, fallbacks=0)

    def fallback(self):
        self.resume_at = time.monotonic() + 1800
        self.valid = self.refresh_at = 0
        self.deadline = None
        self.partial = 0
        self.trial_pairs = self.trial_wins = self.trial_promos = 0
        self.live = False
        self.seen.clear()
        self.stats['fallbacks'] += 1
        self.stats.update(mode='fallback', selected=0)
        self.selected.clear()

    def request(self):
        now = time.monotonic()
        if now < self.resume_at:
            return None
        if self.deadline and now >= self.deadline and not self.live:
            self.fallback()
            return None
        if now >= self.refresh_at:
            self.peers = self.load()
            self.stats['eligible'] = len(self.peers)
            self.refresh_at = now + (60 if self.peers else 10)
        if not self.peers:
            self.stats.update(mode='warming', selected=0)
            self.selected.clear()
            return None
        if self.deadline is None:
            self.deadline = now + 1800
        peers = self.peers
        if len(peers) > BATCH:
            # Keep recently active sources hot, rotating the rest fairly.
            fixed = BATCH // 2
            rest = peers[fixed:]
            idx = self.offset % len(rest)
            peers = peers[:fixed] + (rest[idx:] + rest[:idx])[:BATCH-fixed]
            self.offset += BATCH-fixed
        self.selected = {p.peer.channel_id for p in peers}
        self.stats.update(mode='live' if self.live else 'shadow', selected=len(peers))
        return GetPeerDialogsRequest(peers)

    def check(self, response):
        ids = {d.peer.channel_id for d in response.dialogs
               if isinstance(getattr(d, 'peer', None), types.PeerChannel)}
        if not self.selected.issubset(ids):
            self.stats['partial'] += 1
            self.valid = 0
            self.partial += 1
            if not ids.intersection(self.selected) or self.partial >= 3:
                self.fallback()
            return False
        self.partial = 0
        self.valid += 1
        self.stats['peer_ok'] += 1
        if (not self.live and not self.shadow_only and self.valid >= 30
                and (self.trial_promos or (self.trial_pairs >= 5 and self.trial_wins >= 3))):
            self.live = True
            self.stats['mode'] = 'live'
            log.info('TG peer comparison ready pairs=%s wins=%s', self.stats['paired'], self.stats['wins'])
        return True

    def push(self, message, received, magic):
        if magic:
            # The regular scanner just learned of an active source.
            self.refresh_at = 0
        self.observe(message, received, magic, 'push')

    def observe(self, message, received, magic, route):
        cid = getattr(getattr(message, 'peer_id', None), 'channel_id', None)
        if not cid or (route == 'peers' and cid not in self.selected):
            return
        key = (cid, message.id, getattr(message, 'edit_date', None),
               hash(getattr(message, 'message', None)), magic)
        pair = self.seen.setdefault(key, {})
        if len(self.seen) > 1000:
            self.seen.popitem(last=False)
        if route in pair:
            return
        pair[route] = received
        if len(pair) != 2:
            return
        delta = round((pair['push'] - pair['peers']) * 1000)
        if abs(delta) > 15000:
            return
        self.stats['paired'] += 1
        self.stats['wins'] += int(delta >= 250)
        self.trial_pairs += 1
        self.trial_wins += int(delta >= 250)
        if magic:
            self.trial_promos += int(delta >= 250)
            self.stats['promo_pairs'] += 1
            self.stats['promo_wins'] += int(delta >= 250)
        log.info('TG peer comparison magic=%s edited=%s saved_ms=%s mode=%s',
                 magic, bool(key[2]), delta, self.stats['mode'])
