"""A second, bounded way to discover new MagicDrop text promos on the existing MTProto session."""
import asyncio
import logging
import time
from types import SimpleNamespace

from telethon import utils
from telethon.tl import types
from telethon.tl.functions.messages import GetDialogsRequest

log = logging.getLogger('scanner.telegram.dialogs')
PAGE_SIZE = 12
MAX_AGE = 15


class RecentDialogs:
    def __init__(self, client, status, enabled, matches, handler):
        self.client, self.status = client, status
        self.enabled, self.matches, self.handler = enabled, matches, handler
        self.started = None
        self.recent = {}
        self.failures = 0
        self.successes = 0
        self.interval = 4
        self.minimum = 2
        self.recover_at = 0
        self.report_at = 0
        self.stats = status['telegram_dialogs'] = dict(
            started_at=None, interval=self.interval, calls=0, ok=0, errors=0, flood=0,
            candidates=0, archived_seen=0, last_ok=None, retry_at=None, last_error=None,
            interrupted=0, slow=0, minimum=self.minimum)

    def slow_down(self):
        # Telethon can sleep on short flood waits internally, resulting in
        # a slow reply or a timeout instead of a visible FloodWaitError.
        self.minimum = min(6, max(4, self.minimum + 1))
        self.recover_at = time.monotonic() + 1800
        self.successes = 0
        self.interval = min(60, max(self.minimum, self.interval * 2))
        self.stats.update(minimum=self.minimum, interval=self.interval)

    async def process(self, result, now):
        # Never read private-chat text, and don't use iter_dialogs here: it also
        # seeds the update state (pts), which should stay independent of this race.
        chats = {c.id: c for c in getattr(result, 'chats', ())
                 if getattr(c, 'broadcast', False) and not getattr(c, 'left', False)}
        tops = {}
        for dialog in getattr(result, 'dialogs', ()):
            peer = getattr(dialog, 'peer', None)
            if isinstance(peer, types.PeerChannel) and peer.channel_id in chats:
                tops[peer.channel_id] = dialog.top_message
                if getattr(dialog, 'folder_id', None) == 1:
                    self.stats['archived_seen'] += 1
        self.recent = {k: expiry for k, expiry in self.recent.items() if expiry >= now}
        for message in reversed(getattr(result, 'messages', ())):
            peer = getattr(message, 'peer_id', None)
            if not isinstance(peer, types.PeerChannel) or tops.get(peer.channel_id) != message.id:
                continue
            stamp = getattr(message, 'date', None)
            if not stamp or getattr(message, 'out', False) or getattr(message, 'action', None):
                continue
            published = stamp.timestamp()
            if published < max(self.started, now - MAX_AGE) or published > now + 2:
                continue
            key = (peer.channel_id, message.id, getattr(message, 'edit_date', None))
            if key in self.recent:
                continue
            self.recent[key] = published + MAX_AGE
            chat = chats[peer.channel_id]
            if not self.enabled(chat) or not self.matches(message):
                continue
            self.stats['candidates'] += 1
            await self.handler(SimpleNamespace(chat=chat, chat_id=utils.get_peer_id(peer),
                                               message=message, from_dialogs=True))

    async def poll(self):
        if self.status.get('telegram') != 'online' or not self.client.is_connected():
            return 2
        if self.started is None:
            self.started = time.time()
            self.stats['started_at'] = int(self.started)
        start = time.monotonic()
        self.stats['calls'] += 1
        try:
            # One page, no pagination, no folder filter, no read acknowledgements.
            request = GetDialogsRequest(offset_date=None, offset_id=0, offset_peer=types.InputPeerEmpty(),
                                        limit=PAGE_SIZE, hash=0, exclude_pinned=False, folder_id=None)
            async with asyncio.timeout(8):
                result = await self.client(request)
            rpc = time.monotonic() - start
            now = time.time()
            await self.process(result, now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.successes = 0
            self.failures = min(6, self.failures + 1)
            self.stats['errors'] += 1
            wait = getattr(exc, 'seconds', 0) or 0
            if wait:
                self.stats['flood'] += 1
            if wait or isinstance(exc, TimeoutError):
                self.slow_down()
            else:
                self.interval = min(60, max(5, self.interval * 2))
            delay = max(wait + 2, 15 * 2**self.failures)
            self.stats.update(last_error=type(exc).__name__, retry_at=int(time.time()+delay),
                              interval=self.interval)
            log.warning('TG dialogs deferred reason=%s delay=%ss', type(exc).__name__, delay)
            return delay

        self.failures = 0
        self.successes += 1
        # Only accelerate after stable responses. A slow RPC or a timeout backs off
        # this task alone, never the push handler or the other monitors.
        if rpc > 2:
            self.stats['slow'] += 1
            self.slow_down()
        elif self.successes >= 30:
            if self.minimum > 2 and start >= self.recover_at:
                self.minimum -= 1
                self.recover_at = start + 1800
                self.stats['minimum'] = self.minimum
            self.interval = max(self.minimum, self.interval // 2)
            self.successes = 0
        self.stats['ok'] += 1
        self.stats.update(last_ok=int(now), rpc_ms=round(rpc * 1000), interval=self.interval,
                          retry_at=None, last_error=None)
        if start >= self.report_at or self.stats['ok'] == 30:
            log.info('TG dialogs ready interval=%ss rpc_ms=%s ok=%s errors=%s candidates=%s archived_seen=%s',
                     self.interval, self.stats['rpc_ms'], self.stats['ok'], self.stats['errors'],
                     self.stats['candidates'], self.stats['archived_seen'])
            self.report_at = start + 900
        return max(1, self.interval - (time.monotonic() - start))

    async def run(self):
        while True:
            try:
                delay = await self.poll()
            except asyncio.CancelledError:
                # A disconnected Telethon sender cancels the RPC future, not
                # this task. Only a task cancellation means scanner shutdown.
                if asyncio.current_task().cancelling():
                    raise
                self.successes = 0
                self.stats['interrupted'] += 1
                delay = max(2, self.interval)
                self.stats.update(last_error='Interrupted', retry_at=int(time.time()+delay))
                self.report_at = 0
                log.warning('TG dialogs interrupted, retrying after reconnect in %ss', delay)
            await asyncio.sleep(delay)
