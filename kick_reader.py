"""Read public Kick chat snapshots without posting to chat."""
import asyncio
import logging
import time
from collections import deque
from datetime import datetime

import aiohttp

NAME = 'helin139ban'
CHANNEL = 32081584
URL = f'https://kick.com/api/v2/channels/{CHANNEL}/messages'
log = logging.getLogger('kick')


def consume(messages, seen, status, handle, now):
    for msg in reversed(messages):
        mid = msg.get('id')
        if not mid or mid in seen or str(msg.get('chat_id')) != str(CHANNEL):
            continue
        try:
            stamp = datetime.fromisoformat(msg['created_at']).timestamp()
        except (KeyError, ValueError, TypeError):
            continue
        if now - 300 <= stamp <= now + 30:
            content = msg.get('content')
            if isinstance(content, str) and '.' in content:
                added = handle(content)
                if added:
                    log.info('Kick %s queued %s giveaways', NAME, added)
                    status['kick_queued'] = status.get('kick_queued', 0) + added
            status['kick_messages'] = status.get('kick_messages', 0) + 1
            status['kick_last_message_at'] = int(stamp)
        seen.append(mid)


async def run(session, status, handle):
    seen = deque(maxlen=500)
    status.update(kick='starting', kick_channel=NAME)
    delay = 10
    while True:
        try:
            async with session.get(URL, timeout=aiohttp.ClientTimeout(total=9)) as response:
                response.raise_for_status()
                messages = (await response.json())['data']['messages']
                if not isinstance(messages, list):
                    raise ValueError('Invalid chat snapshot')
            consume(messages, seen, status, handle, time.time())
            if status['kick'] != 'online':
                log.info('Kick %s online snapshot=%s', NAME, len(messages))
            status.update(kick='online', kick_checked_at=int(time.time()))
            delay = 10
        except Exception as exc:
            status['kick'] = 'retrying'
            delay = min(180, delay * 2)
            log.warning('Kick retry %s status=%s', type(exc).__name__, getattr(exc, 'status', None))
        await asyncio.sleep(delay)
