"""Read public Kick chat snapshots without posting to chat."""
import asyncio
import logging
import time
from collections import deque
from datetime import datetime

import aiohttp

CHANNELS = {'helin139ban': 32081584, 'nem3c': 27917353}
log = logging.getLogger('kick')


def consume(messages, seen, status, handle, now, name):
    for msg in reversed(messages):
        mid = msg.get('id')
        if not mid or mid in seen or str(msg.get('chat_id')) != str(CHANNELS[name]):
            continue
        try:
            stamp = datetime.fromisoformat(msg['created_at']).timestamp()
        except (KeyError, ValueError, TypeError):
            continue
        if now - 300 <= stamp <= now + 30:
            content = msg.get('content')
            if isinstance(content, str) and '.' in content:
                added = handle(content, name)
                if added:
                    log.info('Kick %s queued %s giveaways', name, added)
                    status['kick_queued'] = status.get('kick_queued', 0) + added
            status['kick_messages'] = status.get('kick_messages', 0) + 1
            status['kick_last_message_at'] = max(status.get('kick_last_message_at', 0), int(stamp))
        seen.append(mid)


async def run(session, status, handle):
    status.update(kick='starting', kick_channels=dict.fromkeys(CHANNELS, 'starting'))
    await asyncio.gather(*(poll(session, status, handle, name) for name in CHANNELS))


async def poll(session, status, handle, name):
    url = f'https://kick.com/api/v2/channels/{CHANNELS[name]}/messages'
    states = status['kick_channels']
    seen = deque(maxlen=500)
    delay = 10
    while True:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=9)) as response:
                response.raise_for_status()
                messages = (await response.json())['data']['messages']
                if not isinstance(messages, list):
                    raise ValueError('Invalid chat snapshot')
            consume(messages, seen, status, handle, time.time(), name)
            if states[name] != 'online':
                log.info('Kick %s online snapshot=%s', name, len(messages))
            states[name] = 'online'
            status['kick_checked_at'] = int(time.time())
            delay = 10
        except Exception as exc:
            states[name] = 'retrying'
            delay = min(180, delay * 2)
            log.warning('Kick %s retry %s status=%s', name, type(exc).__name__, getattr(exc, 'status', None))
        status['kick'] = states[name] if len(set(states.values())) == 1 else 'partial'
        await asyncio.sleep(delay)
