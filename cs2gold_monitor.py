"""Poll CS2Gold across gaps in public raffle IDs and notify the group once."""

import asyncio
import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import aiohttp

from bandwidth import traffic


CS2GOLD_RAFFLE_API = "https://cs2.gold/api/partners/raffles/{raffle_id}"
CS2GOLD_RAFFLE_URL = "https://cs2.gold/raffle/{raffle_id}"
DEFAULT_FIRST_RAFFLE_ID = 59
DEFAULT_POLL_INTERVAL_SECONDS = 30
NEAR_IDS = 3
SCAN_WINDOW = 100
SWEEP_INTERVAL = 20 * 60
REQUEST_SPACING = 0.3

logger = logging.getLogger("scanner.cs2gold")


class RateLimited(RuntimeError):
    def __init__(self, retry_after):
        super().__init__("CS2Gold returned HTTP 429")
        self.delay = int(retry_after) if retry_after.isdecimal() else 300


async def fetch_cs2gold_raffle(session, raffle_id):
    """Return the raffle payload, None for HTTP 404, and raise for other errors."""
    url = CS2GOLD_RAFFLE_API.format(raffle_id=raffle_id)
    timeout = aiohttp.ClientTimeout(total=15)
    async with session.get(url, timeout=timeout) as response:
        if response.status == 404:
            return None
        if response.status == 429:
            raise RateLimited(response.headers.get("Retry-After", ""))
        if response.status != 200:
            raise RuntimeError(f"CS2Gold returned HTTP {response.status}")
        payload = await response.json()

    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise RuntimeError("CS2Gold returned an invalid raffle response")

    data = payload.get("data")
    raffle = data.get("raffle") if isinstance(data, dict) else None
    if not isinstance(raffle, dict) or raffle.get("id") != raffle_id or "finishedAt" not in raffle:
        raise RuntimeError("CS2Gold response did not contain the requested raffle")
    return data


def format_raffle_notification(raffle_id, raffle_data):
    raffle = raffle_data["raffle"]
    item = raffle.get("item") or {}
    item_name = item.get("marketName") or "Приз не указан"
    from feed import anchor, escape
    state = '🟢 Розыгрыш активен' if raffle.get("finishedAt") is None else '⚪ Розыгрыш завершён'
    url = CS2GOLD_RAFFLE_URL.format(raffle_id=raffle_id)
    return (f"🟡 <b>CS2Gold №{raffle_id}</b>\n\n🎁 <b>{escape(item_name)}</b>\n{state}\n\n"
            + anchor('Перейти к розыгрышу →', url))


class CS2GoldRaffleMonitor:
    def __init__(
        self,
        database_path,
        fetch_raffle,
        send_notification,
        first_raffle_id=DEFAULT_FIRST_RAFFLE_ID,
        poll_interval=DEFAULT_POLL_INTERVAL_SECONDS,
        persist_state=None,
        sleep=asyncio.sleep,
        status=None,
    ):
        if first_raffle_id < 1:
            raise ValueError("first_raffle_id must be positive")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")

        self.database_path = str(database_path)
        self.fetch_raffle = fetch_raffle
        self.send_notification = send_notification
        self.poll_interval = poll_interval
        self.persist_state = persist_state
        self.sleep = sleep
        self.next_sweep = 0
        self._initialize_state(first_raffle_id)
        self.summary = {"next_id": self.next_raffle_id}
        if status is not None:
            status["cs2gold"] = self.summary

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize_state(self, first_raffle_id):
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS cs2gold_raffle_monitor (
                       singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                       next_raffle_id INTEGER NOT NULL
                   )"""
            )
            connection.execute(
                """INSERT OR IGNORE INTO cs2gold_raffle_monitor
                   (singleton, next_raffle_id) VALUES (1, ?)""",
                (first_raffle_id,),
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS cs2gold_gaps (raffle_id INTEGER PRIMARY KEY)"
            )
            connection.commit()
        finally:
            connection.close()

    @property
    def next_raffle_id(self):
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT next_raffle_id FROM cs2gold_raffle_monitor WHERE singleton=1"
            ).fetchone()
            if row is None:
                raise RuntimeError("CS2Gold raffle monitor state is missing")
            return row[0]
        finally:
            connection.close()

    def _gaps(self):
        with closing(self._connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT raffle_id FROM cs2gold_gaps ORDER BY raffle_id DESC"
            )]

    def _resolve(self, expected, raffle_id, active):
        with closing(self._connect()) as db, db:
            if raffle_id >= expected:
                changed = db.execute(
                    """UPDATE cs2gold_raffle_monitor SET next_raffle_id=?
                       WHERE singleton=1 AND next_raffle_id=?""",
                    (raffle_id + 1, expected),
                )
                db.executemany("INSERT INTO cs2gold_gaps VALUES (?)",
                               ((i,) for i in range(expected, raffle_id)))
                db.execute("DELETE FROM cs2gold_gaps WHERE raffle_id < ?",
                           (raffle_id + 1 - SCAN_WINDOW,))
            else:
                changed = db.execute("DELETE FROM cs2gold_gaps WHERE raffle_id=?", (raffle_id,))
            if changed.rowcount != 1:
                raise RuntimeError("CS2Gold raffle monitor cursor changed unexpectedly")
            if active:
                from scanner_stats import record
                record(db, "raffle", "cs2gold")

    async def check_once(self):
        start = expected = self.next_raffle_id
        sweep = time.monotonic() >= self.next_sweep
        stop = start + (SCAN_WINDOW if sweep else NEAR_IDS)
        # Only revisit known gaps, never delivered IDs or pre-migration history.
        gaps = self._gaps() if sweep else []
        sent = finished = errors = 0
        for index, raffle_id in enumerate([*range(start, stop), *gaps]):
            if raffle_id < expected - SCAN_WINDOW:
                continue
            if index:
                await self.sleep(REQUEST_SPACING)
            self.summary["checking_id"] = raffle_id
            try:
                data = await self.fetch_raffle(raffle_id)
            except RateLimited:
                raise
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError) as exc:
                # One broken response must not block later IDs. If we advance,
                # _resolve keeps the unconfirmed ID for the next sweep.
                errors += 1
                if errors >= 3:
                    raise
                logger.warning("CS2Gold raffle #%s lookup failed (%s), will recheck",
                               raffle_id, type(exc).__name__)
                continue
            if data is None:
                continue
            active = data["raffle"]["finishedAt"] is None
            if active:
                message = format_raffle_notification(raffle_id, data)
                # Stable across checkpoint replay. The group outbox uses positive IDs.
                await self.send_notification(message, -raffle_id)
            self._resolve(expected, raffle_id, active)
            expected = max(expected, raffle_id + 1)
            self.summary["next_id"] = expected
            if active:
                self.summary["last_sent"] = raffle_id
                sent += 1
                logger.info("CS2Gold raffle #%s notification sent", raffle_id)
            else:
                finished += 1
                logger.info("CS2Gold raffle #%s already finished, skipped", raffle_id)
            if self.persist_state is not None:
                await self.persist_state()

        if sweep:
            self.next_sweep = time.monotonic() + SWEEP_INTERVAL
            self.summary["swept_to"] = stop - 1
        self.summary.pop("checking_id", None)
        self.summary.update(checked_at=int(time.time()), last_error="partial" if errors else None)
        logger.info("CS2Gold raffle scan #%s–%s gaps=%s finished=%s sent=%s next=%s",
                    start, stop - 1, len(gaps), finished, sent, expected)
        return bool(sent)

    async def run(self):
        controls = getattr(self, 'controls', None)
        while True:
            if controls:
                await controls.ready('cs2gold')
            delay = (controls.interval('cs2gold') if controls else self.poll_interval) * min(traffic.factor, 4)
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if isinstance(exc, RateLimited):
                    delay = max(delay, exc.delay)
                self.summary["last_error"] = type(exc).__name__
                logger.warning(
                    "CS2Gold raffle check failed at #%s: %s, retry in %ss",
                    self.summary.get("checking_id"), type(exc).__name__, delay,
                )
                await self.sleep(delay)
                continue
            if controls:
                await controls.sleep('cs2gold', delay)
            else:
                await self.sleep(delay)
