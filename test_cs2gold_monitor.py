import tempfile
import unittest
from pathlib import Path

from cs2gold_monitor import (
    CS2GoldRaffleMonitor,
    DEFAULT_POLL_INTERVAL_SECONDS,
    fetch_cs2gold_raffle,
)


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload or {}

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

        async def send(message):
            self.sent_messages.append(message)

        monitor = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59
        )

        self.assertFalse(await monitor.check_once())
        self.assertEqual(monitor.next_raffle_id, 59)
        self.assertEqual(self.fetch_calls, [59])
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

        async def send(message):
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
        )

        self.assertTrue(await monitor.check_once())
        self.assertEqual(monitor.next_raffle_id, 60)
        self.assertIn("CS2Gold №59", self.sent_messages[0])
        self.assertIn("AWP | LongDog", self.sent_messages[0])
        self.assertIn("https://cs2.gold/raffle/59", self.sent_messages[0])
        self.assertEqual(persisted_ids, [60])

        restarted = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59
        )
        self.assertEqual(restarted.next_raffle_id, 60)
        self.assertFalse(await restarted.check_once())
        self.assertEqual(len(self.sent_messages), 1)

    async def test_send_failure_does_not_advance_the_id(self):
        async def fetch(raffle_id):
            return {
                "raffle": {"id": raffle_id, "item": {"marketName": "Knife"}}
            }

        async def send(message):
            raise RuntimeError("Telegram unavailable")

        monitor = CS2GoldRaffleMonitor(
            self.database_path, fetch, send, first_raffle_id=59
        )

        with self.assertRaisesRegex(RuntimeError, "Telegram unavailable"):
            await monitor.check_once()
        self.assertEqual(monitor.next_raffle_id, 59)

    async def test_fetch_treats_only_http_404_as_not_found(self):
        payload = {
            "success": True,
            "data": {
                "raffle": {"id": 59, "item": {"marketName": "Knife"}},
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
