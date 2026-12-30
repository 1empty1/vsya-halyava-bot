"""Local egress estimates. Never collect message bodies, URLs or credentials."""
import asyncio
import json
import logging
import time
from contextvars import ContextVar
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import aiohttp


class Traffic:
    def __init__(self):
        self.economy = True
        self.day = ''
        self.last = None
        self.month_bytes = 0
        self.day_bytes = 0
        self.by_source = Counter()
        self.measured = False
        self.estimated = 0

    def add(self, source, size):
        self.by_source[source] += size
        self.estimated += size

    def sample(self, sent, day):
        if self.day[:7] != day[:7]:
            self.month_bytes = 0
            self.by_source.clear()
        if self.day != day:
            self.day_bytes = 0
        self.day = day
        self.measured = sent is not None
        if sent is None or self.last is None:
            delta = self.estimated
        else:
            delta = sent - self.last if sent >= self.last else sent
        self.estimated = 0
        self.last = sent
        self.month_bytes += delta
        self.day_bytes += delta

    @property
    def factor(self):
        if not self.economy:
            return 1
        if self.month_bytes >= 4_200_000_000 or self.day_bytes >= 160_000_000:
            return 12
        if self.month_bytes >= 3_500_000_000 or self.day_bytes >= 120_000_000:
            return 4
        return 1

    def update(self):
        try:
            lines = Path('/proc/net/dev').read_text().splitlines()[2:]
            counters = [int(row.split(':')[1].split()[8]) for row in lines
                        if row.split(':')[0].strip() != 'lo']
            sent = sum(counters) if counters else None
        except (OSError, ValueError, IndexError):
            sent = None
        self.sample(sent, datetime.now(timezone.utc).date().isoformat())

    def report(self):
        return dict(day=self.day, day_bytes=self.day_bytes, month_bytes=self.month_bytes,
                    by_source=dict(self.by_source), measured=self.measured, factor=self.factor)

    def start(self, store):
        raw = store.get('traffic_v1', '')
        if raw:
            state = json.loads(raw)
            self.day = state['day']
            self.day_bytes = state['day_bytes']
            self.month_bytes = state['month_bytes']
            self.by_source.update(state['by_source'])
        self.update()

    async def monitor(self, app):
        while True:
            await asyncio.sleep(300)
            previous = self.factor
            self.update()
            if previous != self.factor:
                logging.info('Background polling factor=%s traffic=%s', self.factor, self.month_bytes)
            app['store'].set('traffic_v1', json.dumps(self.report()))
            app['persist_event'].set()


traffic = Traffic()
delivery_http = ContextVar('delivery_http', default=None)


def trace():
    config = aiohttp.TraceConfig()
    hosts = {'api.telegram.org': 'Telegram API', 'cs2.gold': 'CS2Gold',
             'harrydropper.io': 'HarryDropper',
             'api.vk.com': 'VK', 'www.youtube.com': 'YouTube',
             'api.groq.com': 'OCR', 'gql.twitch.tv': 'Twitch',
             'id.twitch.tv': 'Twitch', 'irc-ws.chat.twitch.tv': 'Twitch'}

    async def headers(session, ctx, params):
        size = len(params.url.raw_path_qs) + 20
        size += sum(len(k) + len(v) + 4 for k, v in params.headers.items())
        traffic.add(hosts.get(params.url.host, 'HTTP'), size)

    async def body(session, ctx, params):
        traffic.add(hosts.get(params.url.host, 'HTTP'), len(params.chunk))

    async def connecting(session, ctx, params):
        timing = delivery_http.get()
        if timing is not None:
            timing['start'] = time.monotonic()

    async def connected(session, ctx, params):
        timing = delivery_http.get()
        if timing is not None and 'start' in timing:
            timing['connect_ms'] = round((time.monotonic()-timing['start'])*1000)

    async def reused(session, ctx, params):
        timing = delivery_http.get()
        if timing is not None:
            timing['connect_ms'] = 0

    config.on_request_headers_sent.append(headers)
    config.on_request_chunk_sent.append(body)
    config.on_connection_create_start.append(connecting)
    config.on_connection_create_end.append(connected)
    config.on_connection_reuseconn.append(reused)
    return config
