"""One pass over proposed public Caser handles, separate from notification targets."""
import asyncio
from contextlib import closing
import json
import re
import sqlite3
import time


def _ledger(path, slug=None, outcome=None):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        if slug is None:
            db.execute("""CREATE TABLE IF NOT EXISTS caser_review(
                slug TEXT PRIMARY KEY, checked INTEGER NOT NULL, result TEXT NOT NULL)""")
            return {key: json.loads(data) for key, data in db.execute('SELECT slug,result FROM caser_review')}
        db.execute('INSERT OR IGNORE INTO caser_review VALUES (?,?,?)',
                   (slug, int(time.time()), json.dumps(outcome, ensure_ascii=False)))


def _prize(item):
    if not isinstance(item, dict) or not item.get('status') or not re.fullmatch(
            r'[A-Za-z0-9_-]{3,64}', str(item.get('code') or '')):
        return None
    return {'code': str(item['code']), 'status': str(item['status'])[:24],
            'title': str((item.get('skin') or {}).get('name') or item.get('title') or '')[:130]}


async def discover(path, candidates, read, report, delay=1.0):
    names = list(dict.fromkeys(s for s in candidates if isinstance(s, str)
                               and re.fullmatch('[a-z0-9_-]{2,80}', s)))
    saved = await asyncio.to_thread(_ledger, path)
    report.update(total=len(names), checked=0, missing=0, failed=0, found={}, empty=[], stopped=None)
    failures = 0
    for slug in names:
        result = saved.get(slug)
        if result is None:
            await asyncio.sleep(delay)
            try:
                state = await read(slug+'/state')
                if not isinstance(state, dict) or 'raffle' not in state:
                    raise ValueError('Invalid state')
                await asyncio.sleep(delay)
                draws = await read(slug+'/draws')
                if not isinstance(draws, dict) or 'current' not in draws:
                    raise ValueError('Invalid draws')
                result = {'wheel': _prize(state['raffle']), 'ticket': _prize(draws['current']),
                          'recent': next((prize for item in (draws.get('recent') or [])
                                          if (prize := _prize(item))), None)}
            except Exception as exc:
                if str(exc) in ('HTTP 403', 'HTTP 429'):
                    report['stopped'] = str(exc)
                    return
                result = 'missing' if str(exc) == 'HTTP 404' else 'failed'
            if result != 'failed':
                await asyncio.to_thread(_ledger, path, slug, result)
        report['checked'] += 1
        failures = failures+1 if result == 'failed' else 0
        if result == 'missing':
            report['missing'] += 1
        elif result == 'failed':
            report['failed'] += 1
            if failures >= 4:
                report['stopped'] = 'Repeated errors'
                return
        elif any(result.values()):
            report['found'][slug] = result
        else:
            report['empty'].append(slug)

