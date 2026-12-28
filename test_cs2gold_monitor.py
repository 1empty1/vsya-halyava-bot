import sqlite3
import tempfile
import unittest
from pathlib import Path

from cs2gold_monitor import (
    CS2GoldRaffleMonitor,
    DEFAULT_POLL_INTERVAL_SECONDS,
    RateLimited,
    fetch_cs2gold_raffle,
)


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload or {}
        self.headers = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return self.responses.pop(0)


async def no_sleep(seconds):
    pass


class CS2GoldRaffleMonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_directory.name) / "scanner.sqlite3"
        self.sent_messages = []
        self.fetch_calls = []

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_default_poll_interval_is_thirty_seconds(self):
        self.assertEqual(DEFAULT_POLL_INTERVAL_SECONDS, 30)

    async def test_not_found_keeps_waiting_for_the_same_id(self):
        async def fetch(raffle_id):
            self.fetch_calls.append(raffle_id)
            return None

        async def send(message, token):
            self.sent_messages.append(message)

        monitor = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59, sleep=no_sleep
        )

        self.assertFalse(await monitor.check_once())
        self.assertEqual(monitor.next_raffle_id, 59)
        self.assertEqual(self.fetch_calls, list(range(59, 159)))
        self.fetch_calls.clear()
        self.assertFalse(await monitor.check_once())
        self.assertEqual(self.fetch_calls, [59, 60, 61])
        self.assertEqual(self.sent_messages, [])

    async def test_publishes_once_then_moves_to_the_next_id(self):
        raffle = {
            "id": 59,
            "finishedAt": None,
            "item": {"marketName": "AWP | LongDog (Minimal Wear)"},
        }

        async def fetch(raffle_id):
            self.fetch_calls.append(raffle_id)
            return {"raffle": raffle} if raffle_id == 59 else None

        async def send(message, token):
            self.sent_messages.append(message)

        persisted_ids = []

        async def persist():
            persisted_ids.append(monitor.next_raffle_id)

        monitor = CS2GoldRaffleMonitor(
            self.database_path,
            fetch,
            send,
            first_raffle_id=59,
            persist_state=persist,
            sleep=no_sleep,
        )

        self.assertTrue(await monitor.check_once())
        self.assertEqual(monitor.next_raffle_id, 60)
        self.assertIn("CS2Gold №59", self.sent_messages[0])
        self.assertIn("AWP | LongDog", self.sent_messages[0])
        self.assertIn("https://cs2.gold/raffle/59", self.sent_messages[0])
        self.assertEqual(persisted_ids, [60])

        restarted = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59, sleep=no_sleep
        )
        self.assertEqual(restarted.next_raffle_id, 60)
        self.assertFalse(await restarted.check_once())
        self.assertEqual(len(self.sent_messages), 1)

    async def test_send_failure_does_not_advance_the_id(self):
        async def fetch(raffle_id):
            return {
                "raffle": {"id": raffle_id, "finishedAt": None, "item": {"marketName": "Knife"}}
            }

        async def send(message, token):
            raise RuntimeError("Telegram unavailable")

        monitor = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59
        )

        with self.assertRaisesRegex(RuntimeError, "Telegram unavailable"):
            await monitor.check_once()
        self.assertEqual(monitor.next_raffle_id, 59)

    async def test_existing_cursor_crosses_gap_and_late_publication_survives_restart(self):
        db = sqlite3.connect(self.database_path)
        db.execute("CREATE TABLE cs2gold_raffle_monitor(singleton INTEGER PRIMARY KEY, next_raffle_id INTEGER)")
        db.execute("INSERT INTO cs2gold_raffle_monitor VALUES(1,123)")
        db.commit()
        db.close()
        available = {i: "finished" for i in range(155, 159)}
        available[159] = None

        async def fetch(i):
            self.fetch_calls.append(i)
            if i in available:
                return {"raffle": {"id": i, "finishedAt": available[i]}}

        async def send(body, token):
            self.sent_messages.append(token)

        status = {}
        monitor = CS2GoldRaffleMonitor(self.database_path, fetch, send, sleep=no_sleep, status=status)
        self.assertTrue(await monitor.check_once())
        self.assertEqual(status["cs2gold"]["next_id"], 160)
        self.assertEqual(self.sent_messages, [-159])
        self.assertEqual(min(self.fetch_calls), 123)
        self.fetch_calls.clear()
        available[128] = None
        restarted = CS2GoldRaffleMonitor(self.database_path, fetch, send, sleep=no_sleep)
        self.assertTrue(await restarted.check_once())
        self.assertEqual(restarted.next_raffle_id, 160)
        self.assertNotIn(159, self.fetch_calls)
        restarted.next_sweep = 0
        self.assertFalse(await restarted.check_once())
        self.assertEqual(self.sent_messages, [-159, -128])
        db = sqlite3.connect(self.database_path)
        self.assertEqual(db.execute("SELECT sum(amount) FROM scanner_daily WHERE source='cs2gold'").fetchone()[0], 2)
        db.close()

    async def test_retry_uses_same_telegram_id_and_preserves_progress(self):
        async def fetch(i):
            if i in (60, 62):
                return {"raffle": {"id": i, "finishedAt": None}}

        async def send(body, token):
            self.sent_messages.append(token)
            if len(self.sent_messages) == 2:
                raise TimeoutError()

        monitor = CS2GoldRaffleMonitor(self.database_path, fetch, send, sleep=no_sleep)
        with self.assertRaises(TimeoutError):
            await monitor.check_once()
        self.assertEqual(monitor.next_raffle_id, 61)
        self.assertTrue(await monitor.check_once())
        self.assertEqual(self.sent_messages, [-60, -62, -62])
        self.assertEqual(monitor.next_raffle_id, 63)

    async def test_isolated_error_does_not_hide_later_raffle(self):
        async def fetch(i):
            if i == 59 and not self.sent_messages:
                raise TimeoutError()
            if i in (59, 60):
                return {"raffle": {"id": i, "finishedAt": None}}

        async def send(body, token):
            self.sent_messages.append(token)

        monitor = CS2GoldRaffleMonitor(self.database_path, fetch, send, sleep=no_sleep)
        await monitor.check_once()
        self.assertEqual(monitor.summary["last_error"], "partial")
        monitor.next_sweep = 0
        await monitor.check_once()
        self.assertEqual(self.sent_messages, [-60, -59])
        self.assertEqual(monitor.next_raffle_id, 61)

    async def test_rate_limit_stops_sweep_and_respects_retry_after(self):
        response = FakeResponse(429)
        response.headers["Retry-After"] = "360"
        session = FakeSession([response])
        delays = []

        async def stop(delay):
            delays.append(delay)
            raise StopAsyncIteration

        monitor = CS2GoldRaffleMonitor(self.database_path, lambda i: fetch_cs2gold_raffle(session, i),
                                       None, sleep=stop)
        with self.assertRaises(StopAsyncIteration):
            await monitor.run()
        self.assertEqual(monitor.next_raffle_id, 59)
        self.assertEqual(delays, [360])
        self.assertEqual(monitor.summary["last_error"], RateLimited.__name__)

    async def test_missing_finished_at_is_not_active(self):
        session = FakeSession([FakeResponse(200, {"success": True, "data": {"raffle": {"id": 59}}})])
        with self.assertRaises(RuntimeError):
            await fetch_cs2gold_raffle(session, 59)

    async def test_fetch_treats_only_http_404_as_not_found(self):
        payload = {
            "success": True,
            "data": {
                "raffle": {"id": 59, "finishedAt": None, "item": {"marketName": "Knife"}},
            },
        }
        session = FakeSession([FakeResponse(404), FakeResponse(200, payload)])

        self.assertIsNone(await fetch_cs2gold_raffle(session, 59))
        result = await fetch_cs2gold_raffle(session, 59)
        self.assertEqual(result["raffle"]["id"], 59)
        self.assertEqual(session.urls, [
            "https://cs2.gold/api/partners/raffles/59",
            "https://cs2.gold/api/partners/raffles/59",
        ])

    async def test_http_errors_are_not_mistaken_for_missing_raffles(self):
        session = FakeSession([FakeResponse(503)])

        with self.assertRaisesRegex(RuntimeError, "503"):
            await fetch_cs2gold_raffle(session, 59)


if __name__ == "__main__":
    unittest.main()
