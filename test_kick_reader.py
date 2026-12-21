import unittest
from unittest.mock import Mock
from collections import deque
from kick_reader import consume, CHANNEL
import feed


class KickTests(unittest.TestCase):
    def test_repeated_snapshot_and_stale_messages(self):
        callback = Mock(return_value=1)
        message = dict(id='1', chat_id=CHANNEL, created_at='2026-01-01T00:00:00Z',
                       content='https://dogdrop.io/?g=4x4itq3e')
        seen, status = deque(maxlen=500), {}
        for _ in range(2):
            consume([message, dict(message, id='2', chat_id=1),
                     dict(message, id='3', created_at='2025-01-01T00:00:00Z')],
                    seen, status, callback, 1767225600)
        callback.assert_called_once_with(message['content'])
        self.assertEqual(status['kick_queued'], 1)
        self.assertIn('https://kick.com/helin139ban', feed.source('KICK', 'helin139ban'))
