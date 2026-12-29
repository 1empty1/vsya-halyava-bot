"""Lifecycle and encrypted database checkpoints for the headless scanner."""
import asyncio
import logging
import os
import time
from pathlib import Path
from bot import Store

log = logging.getLogger('scanner')

class StatusQueue:
    def __init__(self, status):
        self.status = status

    def put(self, text):
        if '[TWITCH PROMO]' in text:
            log.info('%s', text.strip())
        elif '[TWITCH CANDIDATE REVIEW]' in text:
            log.info('%s', text.strip())
        elif '[TWITCH HEALTH]' in text or '[TWITCH CONNECTION]' in text:
            log.info('%s', text.strip())
        elif '[TG STATE]' in text:
            self.status['telegram'] = 'online' if 'ONLINE' in text else 'reconnecting' if 'RECONNECT' in text else 'unauthorized'
            log.info('Scanner Telegram: %s', self.status['telegram'])
        elif '[TWITCH] IRC' in text:
            self.status['twitch'] = 'connected'
            log.info('Scanner Twitch connected')
        elif '[TWITCH] Подключено' in text:
            import re
            counts = re.search(r'(\d+)/(\d+)', text)
            if counts:
                self.status['twitch_channels'] = int(counts[1])
                self.status['twitch_total'] = int(counts[2])
        elif '[VK HEALTH]' in text:
            self.status['vk'] = 'online'
            self.status['vk_checked_at'] = int(time.time())
        elif '[VK] Инициализация' in text:
            self.status['vk'] = 'starting'
        elif '[ОШИБКА' in text or 'ОШИБКА]' in text:
            self.status['last_error_at'] = int(time.time())
            if text.startswith('[ОШИБКА ПЕРЕСЫЛКИ TWITCH]'):
                log.warning('Twitch promo delivery retry: %s', text.split(']', 1)[-1].strip())
            else:
                log.warning('Scanner error: %s', text.strip())

async def restore_current(database, path, name='scanner'):
    """Only expose a copy that was current at the end of the restore."""
    from incremental import RowCheckpoint
    for _ in range(3):
        checkpoint = RowCheckpoint(database, name)
        for suffix in ('-wal', '-shm'):
            Path(str(path)+suffix).unlink(missing_ok=True)
        # Wait for the executor to finish before closing its database.
        restore = asyncio.create_task(checkpoint.restore(path))
        try:
            await asyncio.shield(restore)
        except asyncio.CancelledError:
            await asyncio.gather(restore, return_exceptions=True)
            raise
        revision = await asyncio.to_thread(database.read_revision, name)
        if revision is not None and checkpoint.version == revision:
            return checkpoint
        log.info('%s revision changed during restore; fetching a fresh copy', name)
    raise RuntimeError(f'{name} revision kept changing during restore')


async def start(app):
    directory = Path(os.getenv('SCANNER_DATA_DIR', '/tmp/halyava'))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory/'scanner.sqlite3'
    checkpoint = await restore_current(app['snapshot_db'], path)
    if not path.exists():
        raise RuntimeError('Migrated scanner database is required')
    import scanner_cloud as scanner
    scanner.init_db()
    scanner.load_seen_promos_from_db()
    scanner.load_seen_ocr_posts_from_db()
    store = Store(path)
    from admin import migrate_channel_duplicates
    try:
        removed = migrate_channel_duplicates(store.db)
        from panel_controls import initialize
        initialize(store.db)
        if 'panel_controls' in app:
            app['panel_controls'].refresh(store.db)
        if removed:
            await checkpoint.save(store)
            log.info('Archived %s duplicate source rows', removed)
    except BaseException:
        store.db.close()
        raise
    if 'panel_journal' in app:
        app['panel_journal'].restore(store)
    app['scanner_store'] = store
    app['scanner_checkpoint'] = checkpoint
    save_requested = asyncio.Event()
    app['scanner_save_requested'] = save_requested

    def request_scanner_save():
        """Request a checkpoint without blocking the scanner event loop."""
        save_requested.set()

    app['request_scanner_save'] = request_scanner_save
    status = {'enabled': True, 'telegram': 'starting', 'twitch': 'starting', 'vk': 'starting',
              'twitch_total': len(scanner.get_channels('TWITCH')),
              'telegram_total': len(scanner.get_channels('TELEGRAM')),
              'vk_total': len(scanner.get_channels('VK'))}
    app['scanner_status'] = status
    queue = StatusQueue(status)

    async def run():
        while True:
            try:
                await scanner.start_scanners(queue, app)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status['last_error_at'] = int(time.time())
                log.warning('Scanner restarting after %s', type(exc).__name__)
            await asyncio.sleep(10)

    async def persist():
        while True:
            try:
                try:
                    await asyncio.wait_for(save_requested.wait(), timeout=30)
                except asyncio.TimeoutError:
                    pass
                save_requested.clear()
                if 'panel_journal' in app:
                    app['panel_journal'].flush(store)
                await checkpoint.save(store)
                status['checkpoint_at'] = int(time.time())
                status['storage_ok'] = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status['storage_ok'] = False
                log.warning('Scanner checkpoint retry: %s', type(exc).__name__)
            await asyncio.sleep(30)

    from partner_catalog import worker
    app['partner_worker'] = asyncio.create_task(worker(store.db, app['session']))
    app['scanner_runner'] = asyncio.create_task(run())
    app['scanner_saver'] = asyncio.create_task(persist())

async def stop(app):
    tasks = [app[key] for key in ('scanner_runner', 'scanner_saver', 'partner_worker')]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    try:
        if 'panel_journal' in app:
            app['panel_journal'].flush(app['scanner_store'])
        await app['scanner_checkpoint'].save(app['scanner_store'])
    finally:
        app['scanner_store'].db.close()
