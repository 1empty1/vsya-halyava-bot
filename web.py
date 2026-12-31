"""Render webhook with encrypted incremental PostgreSQL storage."""
import asyncio
import json
import hmac
import logging
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
import aiohttp
import psycopg2
from aiohttp import web
from incremental import PostgresRows, RowCheckpoint as Checkpoints
from bandwidth import delivery_http, traffic, trace
from bot import Bot, Store, APIError
log = logging.getLogger('halyava')

class SnapshotDatabase(PostgresRows):
    """Reuse a single PostgreSQL session across both stores."""
    def __init__(self, database_url):
        self.database_url = database_url
        self.lock = threading.RLock()
        self.shared = None

    @contextmanager
    def connection(self):
        with self.lock:
            if self.shared is None or self.shared.closed:
                self.shared = self._connect()
            try:
                with self.shared:
                    yield self.shared
            except psycopg2.Error:
                self.close()
                raise

    def _connect(self):
        return psycopg2.connect(self.database_url, sslmode='require', connect_timeout=10,
                               options='-c statement_timeout=15000 -c idle_in_transaction_session_timeout=30000', keepalives=1, keepalives_idle=30,
                               keepalives_interval=10, keepalives_count=3,
                               application_name='halyava-bot')

    def create_table(self):
        connection = self._connect()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute("CREATE TABLE IF NOT EXISTS halyava_state (name TEXT PRIMARY KEY, payload BYTEA NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())")
                cursor.execute("SELECT relrowsecurity FROM pg_class WHERE oid = 'halyava_state'::regclass")
                if not cursor.fetchone()[0]:
                    cursor.execute("ALTER TABLE halyava_state ENABLE ROW LEVEL SECURITY")
        finally:
            connection.close()

    def read_revision(self, name):
        with self.connection() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT revision FROM halyava_revisions WHERE name=%s', (name,))
            row = cursor.fetchone()
            return row[0] if row else None

    def load(self, name):
        connection = self._connect()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute('SELECT payload FROM halyava_state WHERE name=%s', (name,))
                row = cursor.fetchone()
                return bytes(row[0]) if row else None
        finally:
            connection.close()

    def write(self, name, encrypted):
        with self.lock:
            connection = self._connect()
            try:
                with connection, connection.cursor() as cursor:
                    cursor.execute('INSERT INTO halyava_state(name,payload) VALUES(%s,%s) ON CONFLICT(name) DO UPDATE SET payload=EXCLUDED.payload,updated_at=now()',
                                   (name, psycopg2.Binary(encrypted)))
            finally:
                connection.close()

    def close(self):
        with self.lock:
            if self.shared is not None:
                self.shared.close()
                self.shared = None

async def schedule_scanner(app):
    if os.getenv('ENABLE_SCANNER', '0') != '1':
        return
    from scanner_host import start
    render = os.getenv('RENDER') == 'true' or bool(os.getenv('RENDER_INSTANCE_ID'))
    delay = float(os.getenv('SCANNER_HANDOFF_SECONDS', '40' if render else '0'))
    if delay <= 0:
        await start(app)
        return

    # Render drains the old instance only after the new HTTP server is ready.
    # Returning from startup lets it switch webhooks before we restore SQLite.
    status = {'enabled': True, 'telegram': 'starting', 'twitch': 'starting',
              'vk': 'starting', 'handoff_until': int(time.time() + delay)}
    app['scanner_status'] = status

    async def boot():
        log.info('Scanner handoff: delaying restore for %.1fs', delay)
        await asyncio.sleep(delay)
        status.pop('handoff_until', None)
        while True:
            try:
                await start(app)
                log.info('Scanner handoff complete')
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status.update(storage_ok=False, last_error_at=int(time.time()))
                log.warning('Scanner startup will retry: %s', type(exc).__name__)
                await asyncio.sleep(5)

    app['scanner_boot'] = asyncio.create_task(boot(), name='scanner-handoff')


async def run_admin_jobs(app, admin):
    if 'scanner_boot' in app:
        await asyncio.shield(app['scanner_boot'])
    await admin.worker()


async def startup(app):
    app['session'] = aiohttp.ClientSession(trace_configs=[trace()], timeout=aiohttp.ClientTimeout(total=35))
    app['snapshot_db'] = SnapshotDatabase(os.environ['DATABASE_URL'])
    await asyncio.to_thread(app['snapshot_db'].create_table)
    await asyncio.to_thread(app['snapshot_db'].init_rows)
    from migrate_state import migrate
    await asyncio.to_thread(migrate, app['snapshot_db'])
    from scanner_host import restore_current
    path = Path(os.getenv('DATA_PATH', '/tmp/halyava/bot.sqlite3'))
    app['checkpoint'] = await restore_current(app['snapshot_db'], path, 'bot')
    store = Store(path)
    app['store'] = store
    bot = Bot(os.environ['BOT_TOKEN'], store, int(os.environ['SOURCE_CHAT_ID']), [int(x) for x in os.environ['SCANNER_SENDER_IDS'].split(',')])
    bot.session = app['session']
    me = await bot.api('getMe')
    if me['username'].lower() != os.getenv('EXPECTED_BOT_USERNAME', 'vsyaHalyava_bot').lower():
        raise RuntimeError('Unexpected bot identity')
    app['bot'] = bot
    app['lock'] = asyncio.Lock()
    app['persist_event'] = asyncio.Event()
    app['checkpoint_healthy'] = True
    app['healthy'] = True
    from panel_controls import Controls
    from panel_events import Journal
    app['panel_controls'] = Controls(store)
    app['panel_journal'] = Journal(app)
    traffic.start(store)
    traffic.economy = app['panel_controls'].settings['economy']
    app['traffic_worker'] = asyncio.create_task(traffic.monitor(app))
    from promo_ocr import OCRWorker
    app['ocr_worker'] = OCRWorker()
    app['ocr_worker'].settings = app['panel_controls'].settings
    app['worker'] = asyncio.create_task(deliver(app))
    app['persist_worker'] = asyncio.create_task(persist_bot_state(app))
    await schedule_scanner(app)
    from admin import Admin
    bot.admin = Admin(bot, app, {int(x) for x in os.getenv('ADMIN_IDS', '').split(',') if x.strip()})
    app['admin_worker'] = asyncio.create_task(run_admin_jobs(app, bot.admin))
    log.info('Webhook bot ready: @%s', me['username'])

async def webhook(request):
    if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''), os.environ['WEBHOOK_SECRET']):
        raise web.HTTPUnauthorized()
    try:
        update = await request.json()
        if not isinstance(update, dict) or not isinstance(update.get('update_id'), int):
            raise web.HTTPBadRequest()
        app = request.app
        async with app['lock']:
            store = app['store']
            if update['update_id'] >= int(store.get('offset')):
                await app['bot'].update(update)
                store.set('offset', update['update_id']+1)
                app['persist_event'].set()
            app['healthy'] = True
        return web.json_response({'ok': True})
    except web.HTTPException:
        raise
    except Exception as exc:
        log.warning('Webhook retry needed: %s', type(exc).__name__)
        request.app['healthy'] = False
        raise web.HTTPServiceUnavailable()

async def persist_bot_state(app):
    while True:
        await app['persist_event'].wait()
        app['persist_event'].clear()
        try:
            await app['checkpoint'].save(app['store'])
            app['checkpoint_healthy'] = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            app['checkpoint_healthy'] = False
            log.warning('Bot state save will retry: %s', type(exc).__name__)
            await asyncio.sleep(5)
            app['persist_event'].set()

DELIVERY_FALLBACK = 3.0
SEND_INTERVAL = 0.1


MAX_IN_FLIGHT = 6
MAX_STARTS_PER_SECOND = 20


async def deliver(app):
    # One dispatcher reserves each recipient until the request finishes. MagicDrop
    # can start during ordinary sends, without two workers picking the same row.
    bot, store = app['bot'], app['store']
    journal = app.get('panel_journal')
    active = {}
    starts = deque()
    next_regular = next_copy = blocked = 0.0

    async def send(row, magic):
        nonlocal blocked
        try:
            current = store.db.execute("SELECT 1 FROM deliveries WHERE id=? AND state='pending'",
                                       (row['id'],)).fetchone()
            if not current:
                return
            if not store.still_wanted(row):
                store.finish(row['id'], 'cancelled')
                return
            started = time.monotonic()
            queued = time.time() - row['queued_at'] if row['queued_at'] else None
            try:
                timing = journal.promo_timing(row['body']) if magic and row['body'] and journal else None
                http = {}
                token = delivery_http.set(http if timing else None)
                try:
                    await bot.send_delivery(row)
                finally:
                    delivery_http.reset(token)
                confirmed = time.monotonic()
                store.finish(row['id'], 'sent')
                if timing:
                    owner = bool(bot.admin and row['user_id'] in bot.admin.owners)
                    log.info('TG promo DM post=%s owner=%s elapsed=%.3fs connect_ms=%s api_ms=%.0f',
                             row['message_id'], owner, confirmed-timing[0]+timing[1],
                             http.get('connect_ms', 'unknown'), (confirmed-started)*1000)
                if queued is not None:
                    log.info('[DM] post=%s queue_ms=%.0f api_ms=%.0f retries=%s route=%s',
                             row['message_id'], queued * 1000, (time.monotonic()-started)*1000,
                             row['attempts'], ('magic-direct' if row['body'] else 'magic-copy')
                             if magic else 'regular')
            except APIError as exc:
                if exc.code == 403:
                    store.stop(row['user_id'])
                elif exc.code == 400:
                    store.finish(row['id'], 'failed')
                    log.warning('Telegram rejected delivery post=%s', row['message_id'])
                else:
                    store.retry(row['id'], exc.retry_after or 30)
                    if exc.code == 429:
                        blocked = max(blocked, time.monotonic() + (exc.retry_after or 30))
                        log.warning('DM rate limited retry_after=%s', exc.retry_after or 30)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                store.retry(row['id'], 30)
        finally:
            app['persist_event'].set()
            bot.delivery_ready.set()

    try:
        while True:
            try:
                bot.delivery_ready.clear()
                for uid, (task, _) in list(active.items()):
                    if task.done():
                        del active[uid]
                        task.result()
                        app['healthy'] = True
                now = time.monotonic()
                while starts and starts[0] <= now - 1:
                    starts.popleft()
                ready = max(blocked, starts[0] + 1 if len(starts) >= MAX_STARTS_PER_SECOND else 0)
                delay = DELIVERY_FALLBACK
                if ready > now:
                    delay = ready - now
                elif len(active) < MAX_IN_FLIGHT:
                    regular_busy = any(not magic for _, magic in active.values())
                    pending = store.pending(prioritize_magic=True)
                    if bot.admin and journal and len(pending) > MAX_IN_FLIGHT-len(active):
                        # Move an owner's entire MagicDrop queue together to preserve FIFO.
                        priority = {r['user_id'] for r in pending if r['user_id'] in bot.admin.owners
                                    and r['categories'] == '["magicdrop"]' and r['body']
                                    and journal.promo_timing(r['body'])}
                        if priority:
                            pending.sort(key=lambda r: not (r['user_id'] in priority
                                         and r['categories'] == '["magicdrop"]'))
                    for row in pending:
                        uid = row['user_id']
                        if uid in active:
                            continue
                        magic = row['categories'] == '["magicdrop"]'
                        if not magic and regular_busy:
                            break
                        due = (0 if row['body'] else next_copy) if magic else next_regular
                        if due > now:
                            delay = min(delay, due - now)
                            break
                        if not magic:
                            next_regular = now + SEND_INTERVAL
                            regular_busy = True
                        elif not row['body']:
                            next_copy = now + min(.04, SEND_INTERVAL)
                        starts.append(now)
                        active[uid] = (asyncio.create_task(send(row, magic)), magic)
                        if len(active) >= MAX_IN_FLIGHT or len(starts) >= MAX_STARTS_PER_SECOND:
                            break
                try:
                    await asyncio.wait_for(bot.delivery_ready.wait(), delay)
                except asyncio.TimeoutError:
                    pass
            except Exception as exc:
                app['healthy'] = False
                log.warning('Delivery will retry: %s', type(exc).__name__)
                await asyncio.sleep(DELIVERY_FALLBACK)
    finally:
        tasks = [task for task, _ in active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def health(request):
    healthy = request.app.get('healthy', False) and request.app.get('checkpoint_healthy', True)
    healthy = healthy and request.app.get('scanner_status', {}).get('storage_ok', True)
    return web.json_response({'status': 'ok' if healthy else 'retrying'}, status=200 if healthy else 503)

async def cleanup(app):
    cleanup_task = app.get('subscription_cleanup_task')
    if cleanup_task:
        cleanup_task.cancel()
        await asyncio.gather(cleanup_task, return_exceptions=True)
    if 'traffic_worker' in app:
        app['traffic_worker'].cancel()
        await asyncio.gather(app['traffic_worker'], return_exceptions=True)
        # The replacement can already have restored our last checkpoint.
        # Leave periodic egress estimates to traffic.monitor. A final sample
        # alone must not advance the outgoing bot's database revision.
    if app.get('admin_worker'):
        app['admin_worker'].cancel()
        await asyncio.gather(app['admin_worker'], return_exceptions=True)
    if 'scanner_boot' in app:
        app['scanner_boot'].cancel()
        await asyncio.gather(app['scanner_boot'], return_exceptions=True)
    if 'scanner_runner' in app:
        from scanner_host import stop
        await stop(app)
    if 'ocr_worker' in app:
        await app['ocr_worker'].close()
    worker = app.get('worker')
    if worker:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    persist_worker = app.get('persist_worker')
    if persist_worker:
        persist_worker.cancel()
        await asyncio.gather(persist_worker, return_exceptions=True)
    try:
        if 'store' in app:
            await app['checkpoint'].save(app['store'])
    finally:
        if 'store' in app:
            app['store'].db.close()
        await app['session'].close()
        if 'snapshot_db' in app:
            await asyncio.to_thread(app['snapshot_db'].close)

def make_app():
    app = web.Application(client_max_size=1024*1024)
    from panel_api import register
    register(app)
    app.router.add_get('/healthz', health)
    app.router.add_post('/telegram', webhook)
    async def scanner_status(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''),os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        from panel_api import panel_url
        available = bool(panel_url() and request.app.get('scanner_store')
                         and request.app.get('panel_controls') and request.app['panel_controls'].defaults)
        counts = {}
        if available and request.app.get('panel_draws'):
            snapshot = request.app['panel_draws'].snapshot(request.app['panel_controls'])
            counts = {site: sum(r['site'] == site for r in snapshot['rows']) for site in snapshot['sites']}
        return web.json_response({**request.app.get('scanner_status', {'enabled': False}), 'panel_draw_counts': counts,
                                  'traffic': traffic.report(), 'panel_ready': available})
    app.router.add_get('/scanner-status', scanner_status)
    async def channels_audit(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''), os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        scanner = request.app.get('scanner_store')
        if scanner is None:
            raise web.HTTPServiceUnavailable()
        channels = [dict(r) for r in scanner.db.execute('SELECT id,name,platform FROM channels ORDER BY id')]
        jobs = [dict(r) for r in request.app['store'].db.execute('SELECT id,action,platform,name,state,result FROM admin_jobs ORDER BY id DESC LIMIT 30')]
        from partner_catalog import catalog
        payload = {'channels': channels, 'jobs': jobs, 'partners': catalog(scanner.db)}
        if scanner.db.execute("SELECT 1 FROM sqlite_master WHERE name='partner_profiles'").fetchone():
            payload['profiles_checked'] = scanner.db.execute(
                "SELECT COUNT(*) FROM partner_profiles WHERE checked > strftime('%s','now')-86400"
            ).fetchone()[0]
        return web.json_response(payload, headers={'Cache-Control':'no-store'})
    app.router.add_get('/admin/channels-audit', channels_audit)

    def _telegram_name_key(value):
        value = str(value or '').strip().lower().rstrip('/')
        for prefix in ('https://t.me/', 'http://t.me/', 't.me/'):
            if value.startswith(prefix):
                value = value[len(prefix):]
                break
        return value.lstrip('@')

    async def subscription_cleanup(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''),
                                   os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        if request.method == 'GET':
            return web.json_response(request.app.get('subscription_cleanup_status', {'state': 'idle'}),
                                     headers={'Cache-Control': 'no-store'})
        try:
            body = await request.json()
        except (ValueError, json.JSONDecodeError):
            body = {}
        destructive = body.get('confirm') == 'leave-untracked'
        dry_run = not destructive
        task = request.app.get('subscription_cleanup_task')
        if task and not task.done():
            raise web.HTTPConflict(text='Subscription cleanup is already running')

        async def run():
            status = {'state': 'running', 'dry_run': dry_run, 'scanned': 0,
                      'candidates': 0, 'left': 0, 'failed': []}
            request.app['subscription_cleanup_status'] = status
            try:
                scanner = request.app.get('scanner_store')
                client = request.app.get('scanner_telegram_client')
                if scanner is None or client is None or not client.is_connected():
                    raise RuntimeError('Telegram scanner is not ready')
                from telethon.tl.functions.channels import LeaveChannelRequest
                from telethon.tl.types import Channel

                keep = {_telegram_name_key(row[0]) for row in scanner.db.execute(
                    "SELECT name FROM channels WHERE platform='TELEGRAM'")}
                forward_group = os.environ.get('TG_FORWARD_GROUP', '')
                if forward_group:
                    keep.update({forward_group, forward_group.removeprefix('-100'),
                                 forward_group.removeprefix('-')})
                # These sources are handled explicitly by scanner_cloud.py and
                # may be absent from the generic Telegram source table.
                keep.update({_telegram_name_key(name) for name in (
                    'jabka_skin', 'jabkaskinchat', 'givalox',
                    'bandurka34', 'magicproverka', 'team1uke',
                    'plusvibeee', 'plusvibeeeChat')})
                keep.update({'2007494177', '2082305863',
                             '-1002007494177', '-1002082305863'})
                candidates = []
                async for dialog in client.iter_dialogs():
                    entity = dialog.entity
                    if not isinstance(entity, Channel):
                        continue
                    status['scanned'] += 1
                    keys = {_telegram_name_key(getattr(entity, 'username', None)),
                            str(getattr(entity, 'id', '')),
                            f"-100{getattr(entity, 'id', '')}"}
                    if keys.isdisjoint(keep):
                        candidates.append(entity)
                status['candidates'] = len(candidates)
                if dry_run:
                    status.update(state='done', candidate_usernames=[e.username for e in candidates
                                                                       if getattr(e, 'username', None)])
                    return
                for entity in candidates:
                    try:
                        await client(LeaveChannelRequest(entity))
                        status['left'] += 1
                        await asyncio.sleep(0.35)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        seconds = getattr(exc, 'seconds', 0)
                        if seconds:
                            await asyncio.sleep(min(seconds, 900))
                            try:
                                await client(LeaveChannelRequest(entity))
                                status['left'] += 1
                                continue
                            except Exception as retry_exc:
                                exc = retry_exc
                        status['failed'].append({'id': getattr(entity, 'id', None),
                                                 'username': getattr(entity, 'username', None),
                                                 'error': type(exc).__name__})
                status['state'] = 'done'
            except asyncio.CancelledError:
                status['state'] = 'cancelled'
                raise
            except Exception as exc:
                status.update(state='failed', error=type(exc).__name__)
                log.warning('Subscription cleanup failed: %s', type(exc).__name__)

        request.app['subscription_cleanup_task'] = asyncio.create_task(run(), name='subscription-cleanup')
        return web.json_response({'state': 'running', 'dry_run': dry_run}, status=202)

    app.router.add_post('/admin/telegram-subscriptions-cleanup', subscription_cleanup)
    app.router.add_get('/admin/telegram-subscriptions-cleanup', subscription_cleanup)

    async def telegram_subscriptions_join_missing(request):
        """Join public Telegram sources that are present in the scanner database.

        This deliberately uses the database as the allow-list. It never searches
        for or joins arbitrary dialogs, and it skips private entities and users.
        """
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''),
                                   os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        if request.method == 'GET':
            return web.json_response(request.app.get('subscription_join_status', {'state': 'idle'}),
                                     headers={'Cache-Control': 'no-store'})
        try:
            body = await request.json()
        except (ValueError, json.JSONDecodeError):
            body = {}
        if body.get('confirm') != 'join-missing':
            raise web.HTTPBadRequest(text='Confirmation required')
        task = request.app.get('subscription_join_task')
        if task and not task.done():
            raise web.HTTPConflict(text='Subscription join is already running')

        async def run():
            import re
            from telethon.errors import FloodWaitError
            from telethon.tl.functions.channels import JoinChannelRequest
            from telethon.tl.functions.contacts import ResolveUsernameRequest
            from telethon.tl.types import Channel

            status = {'state': 'running', 'scanned': 0, 'candidates': 0,
                      'joined': 0, 'skipped': 0, 'failed': []}
            request.app['subscription_join_status'] = status
            try:
                scanner = request.app.get('scanner_store')
                client = request.app.get('scanner_telegram_client')
                if scanner is None or client is None or not client.is_connected():
                    raise RuntimeError('Telegram scanner is not ready')

                def key(value):
                    value = str(value or '').strip().lower().rstrip('/')
                    for prefix in ('https://t.me/', 'http://t.me/', 't.me/'):
                        if value.startswith(prefix):
                            value = value[len(prefix):]
                            break
                    return value.lstrip('@')

                joined = set()
                async for dialog in client.iter_dialogs():
                    entity = dialog.entity
                    if not isinstance(entity, Channel):
                        continue
                    joined.update({key(getattr(entity, 'username', None)),
                                   str(getattr(entity, 'id', '')),
                                   f"-100{getattr(entity, 'id', '')}"})

                sources = [str(row[0]).strip() for row in scanner.db.execute(
                    "SELECT name FROM channels WHERE platform='TELEGRAM'")]
                candidates = []
                for source in sources:
                    aliases = {key(source)}
                    if re.fullmatch(r'-?100?\d+', source):
                        raw = source.removeprefix('-100').removeprefix('-')
                        aliases.update({raw, f'-100{raw}'})
                    if aliases.isdisjoint(joined):
                        candidates.append(source)
                status['scanned'] = len(sources)
                status['candidates'] = len(candidates)
                status['candidate_names'] = candidates[:200]

                for source in candidates:
                    try:
                        username = key(source)
                        # Numeric IDs and labels with spaces are private/legacy
                        # records. They cannot be joined without an invite.
                        if not re.fullmatch(r'[a-z0-9_]{4,32}', username):
                            status['skipped'] += 1
                            continue
                        resolved = await asyncio.wait_for(
                            client(ResolveUsernameRequest(username)), 10)
                        entity = next((chat for chat in getattr(resolved, 'chats', [])
                                       if isinstance(chat, Channel)), None)
                        if not isinstance(entity, Channel) or not (
                                getattr(entity, 'broadcast', False) or getattr(entity, 'megagroup', False)):
                            status['skipped'] += 1
                            continue
                        if not getattr(entity, 'username', None):
                            status['skipped'] += 1
                            continue
                        if not getattr(entity, 'left', False):
                            status['skipped'] += 1
                            continue
                        await client(JoinChannelRequest(entity))
                        status['joined'] += 1
                        await asyncio.sleep(0.35)
                    except FloodWaitError as exc:
                        status['failed'].append({'name': source, 'error': 'FloodWait',
                                                 'seconds': exc.seconds})
                        break
                    except asyncio.CancelledError:
                        raise
                    except asyncio.TimeoutError:
                        status['failed'].append({'name': source, 'error': 'Timeout'})
                    except Exception as exc:
                        status['failed'].append({'name': source, 'error': type(exc).__name__})
                status['state'] = 'done'
            except asyncio.CancelledError:
                status['state'] = 'cancelled'
                raise
            except Exception as exc:
                status.update(state='failed', error=type(exc).__name__)
                log.warning('Subscription join failed: %s', type(exc).__name__)

        request.app['subscription_join_task'] = asyncio.create_task(run(), name='subscription-join')
        return web.json_response({'state': 'running'}, status=202)

    app.router.add_post('/admin/telegram-subscriptions-join-missing', telegram_subscriptions_join_missing)
    app.router.add_get('/admin/telegram-subscriptions-join-missing', telegram_subscriptions_join_missing)
    async def telegram_backfill(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''),
                                   os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        scanner = request.app.get('telegram_backfill')
        if scanner is None:
            raise web.HTTPServiceUnavailable(text='Telegram scanner is not ready')
        try:
            body = await request.json()
            start = int(body['start'])
            end = int(body['end'])
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text='Expected integer start and end timestamps')
        now = int(time.time())
        if not now-86400 <= start < end <= now or end-start > 6*3600:
            raise web.HTTPBadRequest(text='Backfill range must be at most six hours in the last day')
        task = request.app.get('telegram_backfill_task')
        if task and not task.done():
            raise web.HTTPConflict(text='Telegram backfill is already running')
        request.app['telegram_backfill_status'] = {'state':'running','start':start,'end':end}
        async def run():
            try:
                result = await scanner(start, end)
                request.app['telegram_backfill_status'] = {'state':'done', **result}
            except asyncio.CancelledError:
                request.app['telegram_backfill_status'] = {'state':'cancelled'}
                raise
            except Exception as exc:
                request.app['telegram_backfill_status'] = {'state':'failed','error':type(exc).__name__}
                log.warning('Telegram backfill failed: %s', type(exc).__name__)
        request.app['telegram_backfill_task'] = asyncio.create_task(run(), name='telegram-backfill')
        return web.json_response({'state':'running','start':start,'end':end},status=202)
    async def telegram_backfill_status(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''),
                                   os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        return web.json_response(request.app.get('telegram_backfill_status', {'state':'idle'}),
                                 headers={'Cache-Control':'no-store'})
    app.router.add_post('/admin/telegram-backfill', telegram_backfill)
    app.router.add_get('/admin/telegram-backfill', telegram_backfill_status)
    async def channel_add(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''), os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        if request.app.get('scanner_store') is None:
            raise web.HTTPServiceUnavailable(text='Scanner is starting')
        from admin import normalize_channel
        body = await request.json()
        if not isinstance(body, dict) or body.get('platform') not in ('TELEGRAM', 'TWITCH') or not isinstance(body.get('name'), str):
            raise web.HTTPBadRequest()
        if body['platform'] == 'TELEGRAM' and body['name'].startswith('https://t.me/+'):
            from telethon import errors
            try:
                result = await asyncio.wait_for(request.app['bot'].admin.join_invited_channel(
                    body['name'].removeprefix('https://t.me/+'), body.get('expected_title')), 60)
                return web.json_response(result, headers={'Cache-Control':'no-store'})
            except errors.FloodWaitError as exc:
                return web.json_response({'error':'FloodWait', 'seconds':exc.seconds}, status=429)
            except (errors.RPCError, ValueError) as exc:
                return web.json_response({'error':type(exc).__name__}, status=422)
        try:
            name = normalize_channel(body['name'], body['platform'])
        except ValueError:
            raise web.HTTPBadRequest()
        from telethon import errors
        try:
            result = await asyncio.wait_for(request.app['bot'].admin.apply(
                {'action':'add', 'platform':body['platform'], 'name':name,
                 'verify_membership':body.get('verify_membership') is True}), 60)
        except errors.FloodWaitError as exc:
            return web.json_response({'error':'FloodWait', 'seconds':exc.seconds}, status=429)
        except (errors.RPCError, ValueError) as exc:
            return web.json_response({'error':type(exc).__name__}, status=422)
        return web.json_response({'result': result}, headers={'Cache-Control':'no-store'})
    app.router.add_post('/admin/channels-add', channel_add)

    async def telegram_sources_delete_batch(request):
        """Remove explicitly confirmed dead Telegram usernames from the source DB."""
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', ''),
                                   os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        body = await request.json()
        names = body.get('names') if isinstance(body, dict) else None
        if body.get('confirm') != 'delete-invalid' or not isinstance(names, list) or not names:
            raise web.HTTPBadRequest(text='Confirmation and names are required')
        if len(names) > 100 or any(not isinstance(name, str) or len(name) > 80 for name in names):
            raise web.HTTPBadRequest(text='Invalid names list')
        scanner = request.app.get('scanner_store')
        if scanner is None:
            raise web.HTTPServiceUnavailable()

        def source_key(value):
            value = str(value).strip().lower().rstrip('/')
            for prefix in ('https://t.me/', 'http://t.me/', 't.me/'):
                if value.startswith(prefix):
                    value = value[len(prefix):]
                    break
            return value.lstrip('@')

        wanted = {source_key(name) for name in names}
        removed = []
        with scanner.db:
            rows = list(scanner.db.execute("SELECT id,name FROM channels WHERE platform='TELEGRAM'"))
            for row in rows:
                if source_key(row['name']) in wanted:
                    scanner.db.execute('DELETE FROM channels WHERE id=?', (row['id'],))
                    removed.append(row['name'])
        await request.app['scanner_checkpoint'].save(scanner)
        request.app.get('scanner_status', {})['telegram_total'] = scanner.db.execute(
            "SELECT count(*) FROM channels WHERE platform='TELEGRAM'").fetchone()[0]
        return web.json_response({'removed': removed, 'count': len(removed)},
                                 headers={'Cache-Control': 'no-store'})

    app.router.add_post('/admin/telegram-sources-delete-invalid', telegram_sources_delete_batch)
    async def sync_twitch(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''), os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        if request.app.get('scanner_store') is None:
            raise web.HTTPServiceUnavailable(text='Scanner is starting')
        try:
            synced = await request.app['bot'].admin.sync_twitch(await request.json())
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc))
        return web.json_response({'synced': synced})

    app.router.add_post('/admin/twitch-sync', sync_twitch)

    async def gemini_probe(request):
        # Owner-only diagnostic: fixed upstream, no key persistence or logging.
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''), os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        body = await request.json()
        key = body.get('api_key', '')
        model = body.get('model', 'gemini-flash-latest')
        if model not in {'gemini-flash-latest', 'gemini-3.8-flash', 'gemini-3.5-flash-lite'}:
            raise web.HTTPBadRequest()
        if not isinstance(key, str) or not key or len(key) > 256:
            raise web.HTTPBadRequest()
        parts = [{'text': 'Reply OK'}]
        if body.get('image'):
            parts = [{'text': 'Transcribe every MagicDrop promo code exactly, preserving I versus 1 and O versus 0. Give the corresponding case name. Do not infer missing characters. Return JSON only: {"items":[{"code":"...","case":"..."}]}.'},
                     {'inline_data': {'mime_type': 'image/jpeg', 'data': body['image']}}]
        started = asyncio.get_running_loop().time()
        try:
            async with request.app['session'].post(
                f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
                headers={'x-goog-api-key': key}, json={'contents': [{'parts': parts}]},
                timeout=aiohttp.ClientTimeout(total=40)) as response:
                data = await response.json()
                texts = [part.get('text', '') for candidate in data.get('candidates', [])
                         for part in candidate.get('content', {}).get('parts', [])]
                return web.json_response({'upstream_status': response.status,
                    'seconds': round(asyncio.get_running_loop().time()-started, 2),
                    'text': '\n'.join(texts),
                    'error': str(data.get('error', {}).get('message', '')).replace(key, '[redacted]')})
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return web.json_response({'error': 'upstream_connection_failed'}, status=502)
    app.router.add_post('/admin/gemini-probe', gemini_probe)
    async def ocr_probe(request):
        if not hmac.compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token',''), os.environ['WEBHOOK_SECRET']):
            raise web.HTTPUnauthorized()
        import tempfile
        import base64
        body=await request.json()
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'probe.jpg'
            path.write_bytes(base64.b64decode(body['image'],validate=True))
            started=asyncio.get_running_loop().time()
            from promo_ocr import caption_cases
            names = caption_cases(body.get('caption', ''))
            try:
                result = await request.app['ocr_worker'].request(path, case_names=names)
            except (RuntimeError, OSError, asyncio.TimeoutError):
                raise web.HTTPBadGateway()
            result['seconds'] = round(asyncio.get_running_loop().time() - started, 3)
            return web.json_response(result)
    app.router.add_post('/admin/ocr-probe', ocr_probe)


    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    return app

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    web.run_app(make_app(), host='0.0.0.0', port=int(os.getenv('PORT', '10000')), access_log=None)
