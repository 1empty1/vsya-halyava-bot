"""Autonomous polling of Upgrader and Caser raffle pages.

Message scanners are useful for low latency, but they cannot discover a raffle
when the source message was missed.  This module keeps a small persistent queue
of profile and raffle URLs and polls the public JSON endpoints directly.
"""

from __future__ import annotations

import asyncio
import hashlib
from html import escape
from email.utils import parsedate_to_datetime
import json
import logging
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import scanner_stats
from deadline_alerts import with_leader

log = logging.getLogger("scanner.referral")

UPGRADER_HOSTS = {"raffles.upgrader.vip", "raffles.upgrader.pro", "raffles.upgrader.best"}
CASER_HOSTS = {"raffles.caser.gg", "raffles.caser.one", "raffles.caser.new"}
CASER_API_BASE = os.getenv("CASER_API_BASE", "https://raffles.caser.one").rstrip("/")
CASER_PUBLIC_BASE = os.getenv("CASER_PUBLIC_BASE", "https://raffles.caser.new").rstrip("/")
CASER_PROFILES_PATH = Path(__file__).with_name('caser_profiles.json')
CASER_CANDIDATES_PATH = Path(__file__).with_name('caser_candidates.json')
# Retire only the owner's 13 confirmed 404s. Never purge historical posts.
RETIRED_CASER = frozenset({
    'closetap', 'closetapehttps', 'cutieroverhttps', 'd9d9volodyahttps', 'd9d9volodyav',
    'enzzai', 'm1xerboyhttps', 'poseidonskiyhttps', 'roman163icehttps', 'roman163icev',
    'sergohttps', 'sheva', 'skywhywalkerj',
})
URL_PATTERN = re.compile(
    r"(?:https?://)?(?:raffles\.)?(?:upgrader\.(?:vip|pro|best)|caser\.(?:gg|one|new))\S+",
    re.IGNORECASE,
)
TRAILING_URL_CHARS = ".,;:!?)]}>\"'"


@dataclass(frozen=True)
class Target:
    site: str
    kind: str
    key: str
    url: str
    slug: str | None = None
    code: str | None = None


def _clean_url(value: str) -> str:
    return value.strip().strip(TRAILING_URL_CHARS)


def parse_target_url(value: str) -> Target | None:
    """Parse a profile or an individual raffle URL from either supported site."""
    raw = _clean_url(value)
    if not raw:
        return None
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = parts.netloc.lower().split(":", 1)[0]
    path = [p for p in parts.path.split("/") if p]
    if host in UPGRADER_HOSTS:
        # Upgrader raffle links normally include the owner's slug:
        # /<profile>/r/<code>. Keep supporting the short /r/<code> form too.
        if len(path) >= 3 and path[1].lower() == "r":
            slug, code = path[0].lower(), path[2].upper()
            if re.fullmatch(r"[A-Za-z0-9_-]{2,80}", slug) and re.fullmatch(r"[A-Z0-9_-]{3,64}", code):
                return Target("upgrader", "raffle", f"{slug}/{code}", f"https://{host}/{slug}/r/{code}", slug=slug, code=code)
        if len(path) >= 2 and path[0].lower() == "r":
            code = path[1].upper()
            if re.fullmatch(r"[A-Z0-9_-]{3,64}", code):
                return Target("upgrader", "raffle", code, f"https://{host}/r/{code}", code=code)
        if path and re.fullmatch(r"[A-Za-z0-9_-]{2,80}", path[0]):
            slug = path[0].lower()
            return Target("upgrader", "profile", slug, f"https://raffles.upgrader.vip/{slug}", slug=slug)
    if host in CASER_HOSTS:
        if len(path) >= 3 and path[1].lower() == "r":
            slug, code = path[0].lower(), path[2].upper()
            if re.fullmatch(r"[A-Za-z0-9_-]{2,80}", slug) and re.fullmatch(r"[A-Z0-9_-]{3,64}", code):
                return Target("caser", "raffle", f"{slug}/{code}", f"{CASER_PUBLIC_BASE}/{slug}/r/{code}", slug=slug, code=code)
        if path and re.fullmatch(r"[A-Za-z0-9_-]{2,80}", path[0]):
            slug = path[0].lower()
            return Target("caser", "profile", slug, f"{CASER_PUBLIC_BASE}/{slug}", slug=slug)
    return None


def extract_targets(text: str) -> list[Target]:
    found: list[Target] = []
    seen: set[tuple[str, str, str]] = set()
    # Adjacent entity URLs may arrive without a separating space.
    text = re.sub(r'(?i)(?<=\S)(?=https?://)', ' ', text or '')
    for match in URL_PATTERN.finditer(text):
        target = parse_target_url(match.group(0))
        if target and (target.site, target.kind, target.key) not in seen:
            found.append(target)
            seen.add((target.site, target.kind, target.key))
    return found


def retry_seconds(value, now):
    """Parse Retry-After in delta seconds or HTTP date form."""
    if not value:
        return None
    try:
        if value.strip().isdigit():
            return int(value)
        return max(0, parsedate_to_datetime(value).timestamp() - now)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class UpgraderPacer:
    """Shared spacing and server-directed pauses across all Upgrader URLs."""
    def __init__(self, report, gap):
        self.report = report
        self.minimum = self.gap = gap
        self.next_at = 0.0
        self.lock = asyncio.Lock()
        self.successes = 0
        self.backoff = 30

    async def wait(self):
        async with self.lock:
            while (delay := self.next_at - time.monotonic()) > 0:
                await asyncio.sleep(delay)
            self.next_at = time.monotonic() + self.gap
            self.report.update(gap=round(self.gap, 2), retry_at=0,
                               requests=self.report.get('requests', 0) + 1)

    def limited(self, header):
        self.successes = 0
        delay = retry_seconds(header, time.time())
        delay = max(5, delay) if delay else self.backoff
        self.backoff = min(300, self.backoff * 2)
        self.gap = min(max(5, self.minimum), self.gap * 1.7)
        self.next_at = max(self.next_at, time.monotonic() + delay)
        self.report.update(hits_429=self.report.get('hits_429', 0) + 1,
                           gap=round(self.gap, 2), retry_at=int(time.time()+self.next_at-time.monotonic()+1))
        log.warning('Upgrader HTTP 429 pause=%.1fs gap=%.2fs', delay, self.gap)

    def success(self):
        self.successes += 1
        if self.successes >= 120:
            self.backoff = 30
            self.gap = max(self.minimum, self.gap * 0.95)
            self.successes = 0


class ReferralPoller:
    """Poll known targets and publish each newly observed active raffle once."""

    def __init__(self, db_path, tg_client, forward_group, msg_queue=None,
                 group_enabled=None, personal_enqueue=None):
        self.db_path = db_path
        self.tg_client = tg_client
        self.forward_group = forward_group
        self.msg_queue = msg_queue
        self.group_enabled = group_enabled or (lambda site: True)
        self.personal_enqueue = personal_enqueue
        self.interval = max(20, int(os.getenv("REFERRAL_POLL_INTERVAL", "45")))
        self.concurrency = max(2, int(os.getenv("REFERRAL_POLL_CONCURRENCY", "10")))
        self.timeout = aiohttp.ClientTimeout(total=max(5, int(os.getenv("REFERRAL_HTTP_TIMEOUT", "12"))))
        self.sitemap_url = os.getenv("UPGRADER_SITEMAP_URL", "https://raffles.upgrader.vip/sitemap.xml")
        self.deadlines = None
        from panel_draws import LiveDraws
        self.live_draws = LiveDraws()
        self.sitemap_interval = max(300, int(os.getenv("REFERRAL_SITEMAP_INTERVAL", "300")))
        self._last_sitemap_refresh = float("-inf")
        self._publish_lock = asyncio.Lock()
        self._initialized = False
        self.report = {'upgrader': {}}
        self.pacer = UpgraderPacer(self.report['upgrader'], max(0.5, float(os.getenv('UPGRADER_REQUEST_GAP', '0.7'))))
        self.caser_interval = max(self.interval, int(os.getenv('CASER_POLL_INTERVAL', '180')))
        if isinstance(getattr(msg_queue, 'status', None), dict):
            msg_queue.status['referrals'] = self.report

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self):
        if self._initialized:
            return
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS referral_targets (
                    id INTEGER PRIMARY KEY,
                    site TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    target_url TEXT NOT NULL,
                    slug TEXT,
                    code TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    seeded INTEGER NOT NULL DEFAULT 1,
                    last_checked TEXT,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    UNIQUE(site, kind, target_key)
                );
                CREATE TABLE IF NOT EXISTS referral_seen (
                    id INTEGER PRIMARY KEY,
                    site TEXT NOT NULL,
                    identity TEXT NOT NULL,
                    raffle_url TEXT NOT NULL,
                    slug TEXT,
                    code TEXT,
                    payload TEXT,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    published INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(site, identity)
                );
                CREATE TABLE IF NOT EXISTS yt_raffles (
                    site TEXT NOT NULL,
                    code TEXT NOT NULL,
                    state TEXT,
                    video TEXT,
                    url TEXT,
                    author TEXT,
                    PRIMARY KEY(site, code)
                );
                """
            )
            # One-time removal, including restored copies. An explicit admin
            # addition can opt a profile back in if the author returns.
            conn.execute("CREATE TABLE IF NOT EXISTS caser_retired(slug TEXT PRIMARY KEY, restored INTEGER DEFAULT 0)")
            conn.executemany('INSERT OR IGNORE INTO caser_retired(slug) VALUES(?)',
                             [(name,) for name in sorted(RETIRED_CASER)])
            removed = conn.execute("""DELETE FROM referral_targets WHERE site='caser'
                AND slug IN (SELECT slug FROM caser_retired WHERE restored=0)""").rowcount
            if removed:
                log.info('Removed %s Caser targets from retired profiles', removed)
            self._repair_upgrader_links(conn)
            # The legacy raffle table is the source of the existing 500+ links.
            # Copying its identities makes the migration idempotent and prevents
            # a deployment from reposting everything that was already delivered.
            rows = conn.execute(
                "SELECT site, raffle_id, raffle_url, channel, first_seen, last_seen "
                "FROM raffles WHERE site IN ('upgrader', 'caser')"
            ).fetchall()
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            for site, raffle_id, raffle_url, channel, first_seen, last_seen in rows:
                identity = self._legacy_identity(site, raffle_id, raffle_url)
                if identity:
                    conn.execute(
                        "INSERT OR IGNORE INTO referral_seen "
                        "(site,identity,raffle_url,slug,code,payload,first_seen,last_seen,published) "
                        "VALUES (?,?,?,?,?,?,?,?,1)",
                        (site, identity, raffle_url, channel, self._legacy_code(site, raffle_id), None,
                         first_seen or now, last_seen or now),
                    )
                target = parse_target_url(raffle_url or "")
                if target:
                    self._insert_target(conn, target, seeded=True)
            # Upgrade restored databases and seed known public profile URLs.
            slugs = {r[0] for r in conn.execute("SELECT DISTINCT slug FROM referral_targets WHERE site='caser'") if r[0]}
            if CASER_PROFILES_PATH.exists():
                slugs.update(json.loads(CASER_PROFILES_PATH.read_text(encoding='utf8')))
            for slug in sorted(slugs):
                if not isinstance(slug, str) or not re.fullmatch(r'[A-Za-z0-9_-]{2,80}', slug):
                    continue
                target = parse_target_url(f'{CASER_PUBLIC_BASE}/{slug}')
                self._insert_target(conn, target, seeded=True)
            conn.commit()
            target_count = conn.execute("SELECT COUNT(*) FROM referral_targets WHERE enabled=1").fetchone()[0]
            seen_count = conn.execute("SELECT COUNT(*) FROM referral_seen").fetchone()[0]
            log.info("Referral poller initialized targets=%s seen=%s interval=%ss concurrency=%s",
                     target_count, seen_count, self.interval, self.concurrency)
            log.info('Caser monitoring profiles=%s wheels=%s',
                     conn.execute("SELECT COUNT(*) FROM referral_targets WHERE site='caser' AND kind='profile' AND enabled=1").fetchone()[0],
                     conn.execute("SELECT COUNT(*) FROM referral_targets WHERE site='caser' AND kind='wheel' AND enabled=1").fetchone()[0])
            self._initialized = True
        finally:
            conn.close()

    @staticmethod
    def _legacy_code(site, raffle_id):
        prefix = f"{site}_"
        return raffle_id[len(prefix):] if isinstance(raffle_id, str) and raffle_id.startswith(prefix) else None

    @staticmethod
    def _legacy_identity(site, raffle_id, raffle_url):
        target = parse_target_url(raffle_url or "")
        if target and target.kind == "raffle":
            return target.key
        code = ReferralPoller._legacy_code(site, raffle_id)
        return code or (target.key if target else raffle_id)

    @staticmethod
    def _insert_target(conn, target: Target, seeded=True):
        if target.site == 'caser' and target.slug in RETIRED_CASER and conn.execute(
                'SELECT 1 FROM caser_retired WHERE slug=? AND restored=0', (target.slug,)).fetchone():
            return
        conn.execute(
            "INSERT INTO referral_targets "
            "(site,kind,target_key,target_url,slug,code,seeded) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(site,kind,target_key) DO UPDATE SET target_url=excluded.target_url, "
            "slug=COALESCE(excluded.slug, referral_targets.slug), code=COALESCE(excluded.code, referral_targets.code)",
            (target.site, target.kind, target.key, target.url, target.slug, target.code, int(bool(seeded))),
        )
        if target.site == 'caser' and target.kind != 'wheel' and target.slug:
            if target.kind != 'profile':
                ReferralPoller._insert_target(conn, Target('caser', 'profile', target.slug,
                                             f'{CASER_PUBLIC_BASE}/{target.slug}', target.slug), seeded)
            else:
                ReferralPoller._insert_target(conn, Target('caser', 'wheel', target.slug,
                                             f'{CASER_PUBLIC_BASE}/{target.slug}', target.slug), seeded)

    def register_url(self, value: str, seeded=True):
        """Register a URL seen by a live message scanner without blocking it."""
        target = parse_target_url(value)
        if not target:
            return None
        conn = self._connect()
        try:
            self._insert_target(conn, target, seeded=seeded)
            # The message scanner already delivered this exact raffle.  Marking
            # it published prevents the background poller from sending a copy.
            if target.kind == "raffle":
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "INSERT OR IGNORE INTO referral_seen "
                    "(site,identity,raffle_url,slug,code,first_seen,last_seen,published) VALUES (?,?,?,?,?,?,?,1)",
                    (target.site, target.key, target.url, target.slug, target.code, now, now),
                )
            conn.commit()
        finally:
            conn.close()
        return target

    @staticmethod
    def extract_sitemap_urls(xml_body: bytes | str) -> list[str]:
        """Return only valid URL locations from a sitemap XML document."""
        root = ET.fromstring(xml_body)
        return [node.text.strip() for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "loc" and node.text and node.text.strip()]

    def _store_sitemap(self, body):
        targets = []
        for value in self.extract_sitemap_urls(body):
            target = parse_target_url(value)
            if target and target.site == "upgrader":
                targets.append(target)
        conn = self._connect()
        try:
            for target in targets:
                self._insert_target(conn, target, seeded=True)
            conn.commit()
        finally:
            conn.close()
        return targets

    async def refresh_sitemap(self, session):
        """Discover profiles and raffle pages listed by Upgrader's sitemap."""
        now = time.monotonic()
        if now - self._last_sitemap_refresh < self.sitemap_interval:
            return 0
        self._last_sitemap_refresh = now
        try:
            await self.pacer.wait()
            async with session.get(self.sitemap_url, headers={"Accept": "application/xml,text/xml,*/*", "User-Agent": "Mozilla/5.0"}) as response:
                if response.status == 429:
                    self.pacer.limited(response.headers.get('Retry-After'))
                    self._last_sitemap_refresh = float("-inf")
                    return 0
                response.raise_for_status()
                body = await response.read()
            targets = await asyncio.to_thread(self._store_sitemap, body)
            self.report['upgrader'].update(sitemap_at=int(time.time()), sitemap_urls=len(targets))
            log.info("Upgrader sitemap refreshed urls=%s profiles=%s raffles=%s", len(targets),
                     sum(t.kind == "profile" for t in targets), sum(t.kind == "raffle" for t in targets))
            return len(targets)
        except Exception as exc:
            log.warning("Upgrader sitemap refresh failed: %s", type(exc).__name__)
            return 0

    async def _request_json(self, session, url):
        last_error = None
        upgrader = urlsplit(url).hostname in UPGRADER_HOSTS
        for attempt in range(3):
            try:
                headers = {
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                    "Referer": url.split("/api/", 1)[0] + "/",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                }
                if upgrader:
                    await self.pacer.wait()
                async with session.get(url, headers=headers) as response:
                    if upgrader and response.status == 429:
                        self.pacer.limited(response.headers.get('Retry-After'))
                        last_error = RuntimeError('HTTP 429')
                        continue
                    if response.status == 404:
                        raise LookupError('HTTP 404')
                    if response.status in (403, 429) or response.status >= 500:
                        raise RuntimeError(f"HTTP {response.status}")
                    response.raise_for_status()
                    body = await response.json(content_type=None)
                    if body is None:
                        raise ValueError('Empty JSON')
                    if upgrader:
                        self.pacer.success()
                    return body
            except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(1.0 * (attempt + 1))
        raise last_error or RuntimeError("request failed")

    async def _poll_target(self, session, row):
        target = Target(row[1], row[2], row[3], row[4], row[5], row[6])
        try:
            if target.site == "upgrader" and target.kind == "profile":
                payload = await self._request_json(session, f"https://raffles.upgrader.vip/api/hosts/{target.slug}")
                if not isinstance(payload, dict) or not isinstance(payload.get('active'), list):
                    raise ValueError('Missing active list')
                items = payload['active'] + [item for item in (payload.get('finished') or [])
                    if isinstance(item, dict) and item.get('status') == 'finished']
                host = (payload or {}).get("host") or {}
                slug = (host.get("page") or target.slug or "").lower()
                return target, [(slug, item) for item in items if isinstance(item, dict)], True, None
            if target.site == "upgrader":
                payload = await self._request_json(session, f"https://raffles.upgrader.vip/api/raffles/{target.code}")
                item = (payload or {}).get("raffle") or payload
                item = with_leader(item, payload)
                return target, [(target.slug or (item.get("host") or {}).get("page"), item)], False, None
            if target.kind == 'wheel':
                payload = await self._request_json(session, f'{CASER_API_BASE}/api/w/{target.slug}/state')
                if payload is None:
                    raise LookupError('HTTP 404')
                if not isinstance(payload, dict) or 'raffle' not in payload:
                    raise ValueError('Invalid Caser wheel state')
                item = payload['raffle']
                if item is not None and not isinstance(item, dict):
                    raise ValueError('Invalid Caser wheel raffle')
                if item is not None and (not item.get('status') or
                        (self._is_active(item) and not self._item_code(item)) or
                        any(item.get(k) is not None and not isinstance(item[k], dict) for k in ('skin', 'prize'))):
                    raise ValueError('Invalid Caser wheel raffle')
                if item and payload.get('entries_total') is not None:
                    item = dict(item, participants=payload['entries_total'])
                return target, ([(target.slug, item)] if item else []), True, None
            if target.kind == "profile":
                payload = await self._request_json(session, f"{CASER_API_BASE}/api/w/{target.slug}/draws")
                item = (payload or {}).get("current")
                return target, ([(target.slug, item)] if isinstance(item, dict) else []), True, None
            payload = await self._request_json(session, f"{CASER_API_BASE}/api/w/{target.slug}/draws/{target.code}")
            item = payload.get("draw") or payload.get("current") or payload
            return target, [(target.slug, with_leader(item, payload))], False, None
        except Exception as exc:
            return target, [], False, exc

    @staticmethod
    def _is_active(item):
        return isinstance(item, dict) and str(item.get("status", "")).lower() in {"active", "open", "running"}

    @staticmethod
    def _item_code(item):
        code = item.get("code") if isinstance(item, dict) else None
        return str(code).upper() if code else None

    def _record(self, target, slug, item, baseline=False):
        code = self._item_code(item)
        if not code or not self._is_active(item):
            return None
        if target.site == "upgrader":
            url = f"https://raffles.upgrader.vip/r/{code}"
            identity = code
        else:
            slug = (slug or target.slug or "").lower()
            url = f"{CASER_PUBLIC_BASE}/{slug}/r/{code}"
            identity = f"{slug}/{code}"
            if target.kind == 'wheel':
                # Round code distinguishes repeated prizes. Prize fields also
                # identify stages when a multi-prize wheel keeps the same code.
                # Prices, players, odds and changing status tags are excluded.
                skin = item.get('skin') or {}
                prize = item.get('prize') or {}
                signature = json.dumps([item.get('created_at'), skin.get('name'),
                                        skin.get('image'), prize.get('index', 1)],
                                       ensure_ascii=False, separators=(',', ':'))
                identity = f"wheel/{slug}/{code}/{hashlib.sha256(signature.encode()).hexdigest()[:24]}"
                url = f'{CASER_PUBLIC_BASE}/{slug}'
        event = {'url': url, 'site': target.site, 'slug': slug, 'code': code,
                 'item': item, 'identity': identity, 'kind': target.kind}
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        conn = self._connect()
        try:
            row = conn.execute("SELECT id,published FROM referral_seen WHERE site=? AND identity=?", (target.site, identity)).fetchone()
            if row:
                conn.execute("UPDATE referral_seen SET last_seen=? WHERE id=?", (now, row[0]))
                conn.commit()
                return None if row[1] or baseline else {**event, 'seen_id': row[0]}
            # The live message scanners reserve exact raffle codes in yt_raffles.
            # Respect that reservation so an API discovery cannot repost a raffle
            # that was already queued from its source message.
            reserved = (None if target.kind == 'wheel' else conn.execute(
                "SELECT 1 FROM yt_raffles WHERE site=? AND code=?", (target.site, code)).fetchone())
            if reserved:
                conn.execute(
                    "INSERT INTO referral_seen (site,identity,raffle_url,slug,code,payload,first_seen,last_seen,published) VALUES (?,?,?,?,?,?,?,?,1)",
                    (target.site, identity, url, slug, code, json.dumps(item, ensure_ascii=False), now, now),
                )
                conn.commit()
                return None
            cursor = conn.execute(
                "INSERT INTO referral_seen (site,identity,raffle_url,slug,code,payload,first_seen,last_seen,published) VALUES (?,?,?,?,?,?,?,?,?)",
                (target.site, identity, url, slug, code, json.dumps(item, ensure_ascii=False), now, now, int(bool(baseline))),
            )
            seen_id = cursor.lastrowid
            if not baseline:
                scanner_stats.record(conn, 'raffle', target.site)
            if target.kind != 'wheel':
                conn.execute(
                    "INSERT OR IGNORE INTO yt_raffles (site,code,state,url,author) VALUES (?,?,?,?,?)",
                    (target.site, code, "external", url, slug),
                )
            conn.commit()
            if baseline:
                return None
            return {**event, 'seen_id': seen_id}
        finally:
            conn.close()

    def _mark_published(self, seen_id):
        conn = self._connect()
        try:
            conn.execute("UPDATE referral_seen SET published=1 WHERE id=?", (seen_id,))
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def error_label(error):
        # Store only stable classifications, never upstream bodies or URLs.
        if isinstance(error, asyncio.TimeoutError):
            return 'Timeout'
        if isinstance(error, aiohttp.ClientResponseError):
            return f'HTTP {error.status}'
        if re.fullmatch(r'HTTP [1-5][0-9]{2}', str(error)) or str(error) in {
                'Invalid Caser wheel state', 'Invalid Caser wheel raffle', 'Empty JSON'}:
            return str(error)
        return type(error).__name__

    def _set_target_state(self, target, error=None):
        conn = self._connect()
        try:
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            if error:
                conn.execute("UPDATE referral_targets SET last_checked=?,fail_count=fail_count+1,last_error=? WHERE site=? AND kind=? AND target_key=?", (now, self.error_label(error), target.site, target.kind, target.key))
            else:
                conn.execute("UPDATE referral_targets SET last_checked=?,fail_count=0,last_error=NULL,seeded=0 WHERE site=? AND kind=? AND target_key=?", (now, target.site, target.kind, target.key))
            conn.commit()
        finally:
            conn.close()

    async def _publish(self, event):
        item = event["item"]
        title = item.get("title") or (item.get("skin") or {}).get("name") or item.get("name") or "Новый розыгрыш"
        source = event["slug"] or "неизвестный профиль"
        site_name = "Upgrader" if event["site"] == "upgrader" else "Caser"
        raffle_type = '\n🎡 Обычное колесо' if event.get('kind') == 'wheel' else ''
        text = (
            f"🎁 **РОЗЫГРЫШ | {site_name}**\n"
            f"👤 Профиль: `{source}`\n"
            f"🎉 {title}{raffle_type}\n\n"
            f"🔗 [Перейти к розыгрышу]({event['url']})\n\n"
            "🛰 Источник: автоматическая проверка страницы розыгрышей"
        )
        async with self._publish_lock:
            if self.msg_queue:
                self.msg_queue.put(f"[AUTO RAFFLE] {site_name} {source} {event['code']}\n")
            route = 'caser_wheel' if event['site'] == 'caser' and event.get('kind') == 'wheel' else event['site']
            if self.forward_group and self.group_enabled(route):
                started = time.monotonic()
                await self.tg_client.send_message(self.forward_group, text, link_preview=False)
                if getattr(self, 'journal', None):
                    self.journal.record(text, 'Группа', 'Отправлено', started)
            elif self.personal_enqueue:
                private_text = (
                    f"🎁 РОЗЫГРЫШ | {site_name}\n"
                    f"👤 Профиль: {escape(str(source))}\n"
                    f"🎉 {escape(str(title))}{raffle_type}\n\n"
                    f"🔗 Перейти к розыгрышу: {escape(str(event['url']))}\n\n"
                    "🛰 Источник: автоматическая проверка страницы розыгрышей"
                )
                self.personal_enqueue(
                    private_text, {event['site']},
                    f"referral:{event['site']}:{event.get('identity', event['code'])}:{event['url']}",
                )
            await asyncio.to_thread(self._mark_published, event["seen_id"])

    def _process_results(self, results):
        """Apply a complete poll's SQLite changes outside the asyncio loop."""
        events = []
        for row, (target, items, is_profile, error) in results:
            if error:
                self._set_target_state(target, error)
                continue
            baseline = bool(row[7])
            for slug, item in items:
                if not isinstance(item, dict):
                    continue
                # A code endpoint reveals its owner. Register it so future
                # giveaways can be found through the profile endpoint.
                if target.kind == 'profile' and not self._is_active(item):
                    continue
                owner = (item.get("host") or {}).get("page") if target.site == "upgrader" else slug
                if target.kind != 'raffle' and owner == target.slug:
                    owner = None
                if owner:
                    profile_url = (
                        f"https://raffles.upgrader.vip/{owner}"
                        if target.site == "upgrader"
                        else f"https://raffles.caser.gg/{owner}"
                    )
                    self.register_url(profile_url, seeded=True)
                event = self._record(target, slug, item, baseline=baseline)
                if event:
                    events.append(event)
            self._set_target_state(target)
        return events

    def _repair_upgrader_links(self, db):
        # Bad legacy URLs captured the protocol of an adjacent link. Keep the
        # original row until the canonical address has actually succeeded.
        rows = db.execute("""SELECT id,kind,target_key FROM referral_targets
            WHERE enabled=1 AND site='upgrader' AND last_error='HTTP 404'
            AND fail_count>=3 AND target_key LIKE '%https'""").fetchall()
        repaired = seeded = 0
        for row_id, kind, key in rows:
            if kind == 'profile' and key in {'dmg5https','kairihttps','kirokihttps','mike4hhttps'}:
                path = key[:-5]
            elif kind == 'raffle' and re.fullmatch('[A-Z0-9]{6}HTTPS', key):
                path = 'r/' + key[:-5]
            else:
                continue
            clean = parse_target_url('https://raffles.upgrader.vip/' + path)
            existing = db.execute("""SELECT enabled,last_checked,last_error FROM referral_targets
                WHERE site='upgrader' AND kind=? AND target_key=?""", (kind, clean.key)).fetchone()
            if existing is None:
                self._insert_target(db, clean, seeded=True)
                seeded += 1
            elif existing[0] and existing[1] and existing[2] is None:
                db.execute("UPDATE referral_targets SET enabled=0 WHERE id=?", (row_id,))
                repaired += 1
        self.report['upgrader'].update(retired_duplicates=repaired, seeded_repairs=seeded)

    def _targets(self, site):
        with closing(self._connect()) as db:
            return db.execute("""SELECT id,site,kind,target_key,target_url,slug,code,seeded,last_error
                FROM referral_targets WHERE enabled=1 AND site=?
                  AND NOT (site='upgrader' AND last_error IS 'HTTP 404' AND fail_count>=3
                           AND last_checked IS NOT NULL AND last_checked>datetime('now','localtime','-1 day'))
                ORDER BY (kind='profile') DESC, (last_error IS 'HTTP 429') DESC, last_checked, id""",
                (site,)).fetchall()

    async def _deliver_events(self, events):
        published = 0
        for event in events:
            try:
                await self._publish(event)
                published += 1
            except Exception as exc:
                log.warning("raffle delivery failed site=%s code=%s: %s", event["site"], event["code"], exc)
        return published

    async def _deadlines(self, session, results, checked):
        if not self.deadlines:
            return

        async def detail(site, slug, code):
            url = (f'https://raffles.upgrader.vip/api/raffles/{code}' if site == 'upgrader' else
                   f'{CASER_API_BASE}/api/w/{slug}/draws/{code}')
            data = await self._request_json(session, url)
            return with_leader(data.get('raffle') or data.get('draw') or data.get('current') or {}, data)

        for row, (target, items, _, error) in results:
            if error:
                continue
            for slug, item in items:
                if not self._is_active(item):
                    continue
                key = (slug if target.site == 'caser' else None, target.kind == 'wheel', self._item_code(item))
                if key in checked:
                    continue
                checked.add(key)
                try:
                    await self.deadlines.check(target, slug, item, bool(row[7]), detail)
                except Exception as exc:
                    self.deadlines.stats['errors'] += 1
                    log.warning('Deadline check failed site=%s reason=%s', target.site, self.error_label(exc))

    async def _poll_upgrader(self):
        self.live_draws.begin('upgrader')
        started = time.monotonic()
        report = self.report['upgrader']
        report.update(started_at=int(time.time()), running=True, checked=0, total=0, requests=0,
                      hits_429=0, published=0, failed=0, saved_requests=0, cycle_error=None,
                      profiles_ok=0, profiles_checked=0, profiles_total=0, issues={})
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            await self.refresh_sitemap(session)
            rows = await asyncio.to_thread(self._targets, 'upgrader')
            previous = sum(row[8] == 'HTTP 429' for row in rows)
            report.update(total=len(rows), profiles_total=sum(row[2]=='profile' for row in rows),
                          previous_429=previous, remaining_429=previous)
            # A profile contains active and recent finished draws. Reuse only
            # explicit code matches from this pass. Unlisted codes are fetched.
            known = {}
            checked = set()
            for row in rows:
                code = row[6]
                if row[2] == 'raffle' and code in known:
                    target = Target(*row[1:7])
                    slug, item = known[code]
                    result = (target, [(slug, item)], False, None)
                    report['saved_requests'] += 1
                else:
                    result = await self._poll_target(session, row)
                target, items, _, error = result
                self.live_draws.observe(result)
                if error is None:
                    for slug, item in items:
                        key = self._item_code(item)
                        if key and (self._is_active(item) or item.get('status') == 'finished'):
                            known[key] = (slug, item)
                # Save and deliver as results arrive, even if a later URL has
                # to wait for Retry-After. Never hide a failed target.
                await self._deadlines(session, [(row, result)], checked)
                events = await asyncio.to_thread(self._process_results, [(row, result)])
                report['published'] += await self._deliver_events(events)
                report['checked'] += 1
                report['failed'] += int(error is not None)
                if error is not None and len(report['issues']) < 60:
                    report['issues'][target.kind+'/'+target.key] = self.error_label(error)
                report['remaining_429'] += int(str(error) == 'HTTP 429') - int(row[8] == 'HTTP 429')
                if target.kind == 'profile':
                    report['profiles_checked'] += 1
                    report['profiles_ok'] += int(error is None)
        self.live_draws.finish('upgrader')
        report.update(running=False, finished_at=int(time.time()), seconds=round(time.monotonic()-started, 1))
        report['last'] = {k: v for k, v in report.items() if k != 'last'}
        log.info('Upgrader profiles=%s/%s checked=%s requests=%s reused=%s HTTP429=%s remaining=%s failed=%s elapsed=%ss',
                 report['profiles_ok'], report['profiles_total'], report['checked'], report['requests'],
                 report['saved_requests'], report['hits_429'], report['remaining_429'], report['failed'], report['seconds'])
        return report['published']

    async def poll_once(self, site=None):
        if site is None:
            return sum(await asyncio.gather(self.poll_once('upgrader'), self.poll_once('caser')))
        if site == 'upgrader':
            return await self._poll_upgrader()
        poll_started = time.monotonic()
        self.live_draws.begin('caser')
        rows = await asyncio.to_thread(self._targets, 'caser')
        self.report.update(started_at=int(time.time()), total=len(rows), checked=0, running=True,
                           caser_profiles=sum(row[2]=='profile' for row in rows),
                           caser_wheels=sum(row[2]=='wheel' for row in rows),
                           retired_present=sum(row[5] in RETIRED_CASER for row in rows))
        if not rows:
            self.live_draws.finish('caser')
            self.report.update(running=False, active={}, errors={}, seconds=0, finished_at=int(time.time()))
            return 0
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            results = [None] * len(rows)
            next_row = 0

            async def worker():
                nonlocal next_row
                while next_row < len(rows):
                    index = next_row
                    next_row += 1
                    row = rows[index]
                    results[index] = (row, await self._poll_target(session, row))
                    self.report['checked'] += 1

            await asyncio.gather(*(worker() for _ in range(min(self.concurrency, len(rows)))))
            fetched_at = time.monotonic()
            # Prefer the already fetched detail page over an extra ranking request.
            with closing(self._connect()) as db:
                paused = {r[0] for r in db.execute("SELECT id FROM referral_targets WHERE enabled=0")}
            results = [(row, result) for row, result in results if row[0] not in paused]
            for _, result in results:
                self.live_draws.observe(result)
            self.live_draws.finish('caser')
            await self._deadlines(session, sorted(results, key=lambda pair: pair[0][2] != 'raffle'), set())
        events = await asyncio.to_thread(self._process_results, results)
        processed_at = time.monotonic()
        wheels = [result for _, result in results if result[0].kind == 'wheel']
        active = {slug: {'code': self._item_code(item),
                         'title': str((item.get('skin') or {}).get('name') or item.get('title') or 'Приз не указан')[:120]}
                  for _, items, _, err in wheels if not err for slug, item in items if self._is_active(item)}
        errors = {target.slug: self.error_label(err) for target, _, _, err in wheels if err}
        if wheels:
            log.info('Caser wheels checked=%s active=%s failed=%s',
                     len(wheels), sum(self._is_active(item) for _, items, _, _ in wheels for _, item in items),
                     sum(error is not None for _, _, _, error in wheels))
        published = await self._deliver_events(events)
        finished_at = time.monotonic()
        self.report.update(running=False, finished_at=int(time.time()), seconds=round(finished_at-poll_started, 1),
                           active=active, errors=errors, published=published, cycle_error=None)
        log.info("poll timings targets=%s fetch=%.3fs sqlite=%.3fs publish=%.3fs total=%.3fs",
                 len(rows), fetched_at-poll_started, processed_at-fetched_at,
                 finished_at-processed_at, finished_at-poll_started)
        return published

    async def _run_site(self, site, interval):
        report = self.report['upgrader'] if site == 'upgrader' else self.report
        controls = getattr(self, 'controls', None)
        while True:
            if controls:
                await controls.ready(site)
            started = time.monotonic()
            try:
                count = await self.poll_once(site)
                if count:
                    log.info("published %s automatically discovered raffles on %s", count, site)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                report.update(running=False, cycle_error=self.error_label(exc))
                self.live_draws.meta[site].update(running=False, failed=1)
                log.exception("referral poll cycle failed on %s", site)
            elapsed = time.monotonic() - started
            if controls:
                await controls.sleep(site, controls.interval(site) - elapsed)
            else:
                await asyncio.sleep(max(1, interval - elapsed))

    async def _review_profiles(self):
        # Discovery is optional. It cannot register users or enqueue posts.
        if not CASER_CANDIDATES_PATH.exists():
            return
        report = self.report['caser_review'] = {}
        try:
            from caser_discovery import discover
            candidates = json.loads(CASER_CANDIDATES_PATH.read_text(encoding='utf8'))
            known = {row[5] for row in await asyncio.to_thread(self._targets, 'caser')}
            names = [s for s in candidates if s not in known and s not in RETIRED_CASER]
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async def read(path):
                    # Yield to normal monitoring and stop on access/rate errors.
                    while self.report.get('running'):
                        await asyncio.sleep(1)
                    async with session.get(f'{CASER_API_BASE}/api/w/{path}',
                                           headers={'Accept':'application/json'}) as response:
                        if response.status != 200:
                            raise RuntimeError(f'HTTP {response.status}')
                        return await response.json(content_type=None)
                await discover(self.db_path, names, read, report)
        except Exception as exc:
            report['stopped'] = self.error_label(exc)
            log.warning('Caser profile review stopped: %s', report['stopped'])

    async def run(self):
        self.initialize()
        await asyncio.gather(self._run_site('upgrader', self.interval),
                             self._run_site('caser', self.caser_interval), self._review_profiles())
