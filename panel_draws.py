"""Small public fields from the regular poll. Never use referral_seen as live state."""
import logging
import re
import time

from deadline_alerts import number, timestamp, total_prize

log = logging.getLogger('panel.draws')
SITES = ('caser', 'upgrader')


def amount(value):
    try:
        return float(number(value))
    except ValueError:
        return None


def describe(target, slug, item, now):
    if not isinstance(item, dict) or str(item.get('status')).lower() not in ('active', 'open', 'running'):
        return
    if any(item.get(k) for k in ('paused', 'closing', 'drawn_at', 'cancel')):
        return
    site = target.site
    code = str(item.get('code') or '').upper()
    if not re.fullmatch('[A-Z0-9_-]{3,64}', code):
        return
    host = item.get('host') or {}
    slug = str(slug or host.get('page') or target.slug or '').lower()
    wheel = target.kind == 'wheel'
    if site == 'caser':
        if not re.fullmatch('[a-z0-9_-]{2,80}', slug):
            return
        url = 'https://raffles.caser.new/' + slug + ('' if wheel else '/r/' + code)
    else:
        url = 'https://raffles.upgrader.vip/r/' + code
    skin = item.get('skin') or item
    image = str(skin.get('image') or '')
    prize = item.get('prize') or {}
    parts = item.get('prizes') or item.get('skins')
    count = len(parts) if isinstance(parts, list) else (amount(prize.get('count')) or 1)
    try:
        price = float(total_prize(item))
    except (ValueError, TypeError, AttributeError):
        price = None
    return dict(site=site, code=code, url=url, slug=slug[:80], author=str(host.get('nick') or slug or code)[:80],
                title=str(skin.get('full') or skin.get('name') or item.get('title') or code)[:150],
                image=image if re.fullmatch('/skin/[0-9]{1,22}', image) else '',
                kind='wheel' if wheel else str(item.get('type') or 'other')[:20],
                price=price, count=count, free=bool(item.get('free')),
                people=amount(item.get('participants', item.get('users'))),
                ticket=amount(item.get('ticket_price', item.get('ticket'))),
                minimum=amount(item.get('min_deposit')), sold=amount(item.get('tickets_total', item.get('sold'))),
                end=timestamp(item.get('ends_at')), manual=item.get('finish_mode') == 'manual',
                hidden=bool(item.get('open_ended')), checked=now)


class LiveDraws:
    def __init__(self):
        self.rows = {site: {} for site in SITES}
        self.seen = {site: set() for site in SITES}
        self.meta = {site: dict(at=None, running=False, failed=0, partial=False) for site in SITES}

    def begin(self, site):
        self.seen[site].clear()
        self.meta[site].update(running=True, failed=0)

    def observe(self, result):
        target, items, _, error = result
        site = target.site
        if error:
            self.meta[site]['failed'] += 1
            return
        now = int(time.time())
        for slug, item in items:
            try:
                row = describe(target, slug, item, now)
                if row:
                    self.rows[site][row['url']] = row
                    self.seen[site].add(row['url'])
                elif isinstance(item, dict) and item.get('code') and site == 'upgrader':
                    self.rows[site].pop('https://raffles.upgrader.vip/r/' + str(item['code']).upper(), None)
            except (TypeError, AttributeError, ValueError, OverflowError):
                self.meta[site]['failed'] += 1
                log.warning('Skipped malformed panel item site=%s', site)

    def finish(self, site):
        self.rows[site] = {k: v for k, v in self.rows[site].items() if k in self.seen[site]}
        self.meta[site].update(running=False, at=int(time.time()), partial=bool(self.meta[site]['failed']))

    def snapshot(self, controls):
        now = int(time.time())
        rows, sites = [], {}
        for site in SITES:
            paused = controls.paused(site)
            meta = self.meta[site]
            cutoff = now - max(1200, 2 * controls.interval(site) + 300)
            stale = bool(meta['at'] and meta['at'] < cutoff)
            sites[site] = dict(meta, paused=paused, stale=stale)
            if not paused:
                rows.extend(r for r in self.rows[site].values()
                            if r['checked'] >= cutoff and (r['end'] is None or r['end'] > now))
        return dict(now=now, rows=rows, sites=sites)
