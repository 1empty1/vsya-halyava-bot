"""Poll the next public CS2Gold raffle and notify the Telegram group once."""

import asyncio
from bandwidth import traffic
import logging
import sqlite3
from pathlib import Path

import aiohttp


CS2GOLD_RAFFLE_API = "https://cs2.gold/api/partners/raffles/{raffle_id}"
CS2GOLD_RAFFLE_URL = "https://cs2.gold/raffle/{raffle_id}"
DEFAULT_FIRST_RAFFLE_ID = 59
DEFAULT_POLL_INTERVAL_SECONDS = 30

logger = logging.getLogger("scanner.cs2gold")


async def fetch_cs2gold_raffle(session, raffle_id):
    """Return the raffle payload, None for HTTP 404, and raise for other errors."""
    url = CS2GOLD_RAFFLE_API.format(raffle_id=raffle_id)
    timeout = aiohttp.ClientTimeout(total=15)
    async with session.get(url, timeout=timeout) as response:
        if response.status == 404:
            return None
        if response.status != 200:
            raise RuntimeError(f"CS2Gold returned HTTP {response.status}")
        payload = await response.json()

    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise RuntimeError("CS2Gold returned an invalid raffle response")

    data = payload.get("data")
    raffle = data.get("raffle") if isinstance(data, dict) else None
    if not isinstance(raffle, dict) or raffle.get("id") != raffle_id:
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
        self._initialize_state(first_raffle_id)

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

    def _advance(self, raffle_id):
        connection = self._connect()
        try:
            cursor = connection.execute(
                """UPDATE cs2gold_raffle_monitor
                   SET next_raffle_id=?
                   WHERE singleton=1 AND next_raffle_id=?""",
                (raffle_id + 1, raffle_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("CS2Gold raffle monitor cursor changed unexpectedly")
            from scanner_stats import record
            record(connection, "raffle", "cs2gold")
            connection.commit()
        finally:
            connection.close()

    async def check_once(self):
        raffle_id = self.next_raffle_id
        raffle_data = await self.fetch_raffle(raffle_id)
        if raffle_data is None:
            logger.info("CS2Gold raffle #%s is not published yet", raffle_id)
            return False

        message = format_raffle_notification(raffle_id, raffle_data)
        await self.send_notification(message)
        self._advance(raffle_id)
        if self.persist_state is not None:
            await self.persist_state()
        logger.info("CS2Gold raffle #%s notification sent", raffle_id)
        return True

    async def run(self):
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "CS2Gold raffle check failed: %s",
                    type(exc).__name__,
                )
            await self.sleep(self.poll_interval * min(traffic.factor, 4))
