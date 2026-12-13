"""Small daily counters in the scanner checkpoint. No message bodies or user IDs."""
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))


def record(db, kind, source, amount=1, now=None):
    now = now or datetime.now(MSK)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS scanner_daily(
            day TEXT, kind TEXT, source TEXT, amount INTEGER,
            PRIMARY KEY(day,kind,source))""")
        db.execute("""INSERT INTO scanner_daily VALUES(?,?,?,?)
            ON CONFLICT(day,kind,source) DO UPDATE SET amount=amount+excluded.amount""",
            (now.date().isoformat(), kind, source, amount))
    except sqlite3.Error:
        logging.exception('Scanner statistics unavailable')


def start(db, now=None):
    now = now or datetime.now(MSK)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='scanner_daily'").fetchone():
        record(db, 'start', now.strftime('%H:%M'), 0, now)
    db.execute('DELETE FROM scanner_daily WHERE day < ?', ((now.date()-timedelta(days=31)).isoformat(),))


def summary(db, day):
    values = {}
    if db and db.execute("SELECT 1 FROM sqlite_master WHERE name='scanner_daily'").fetchone():
        if db.execute("SELECT 1 FROM scanner_daily WHERE kind='start' AND day>?", (day.isoformat(),)).fetchone():
            return None
        for kind, source, n in db.execute('SELECT kind,source,amount FROM scanner_daily WHERE day=?', (day.isoformat(),)):
            values.setdefault(kind, {})[source] = n
        return values
    return None
