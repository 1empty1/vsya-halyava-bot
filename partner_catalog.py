"""Reviewed partner history plus daily public Twitch profile checks."""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

BRANDS = json.loads(Path(__file__).with_name('partners.json').read_text(encoding='utf8'))
UNKNOWN = 'unknown'
GROUPS = set(BRANDS) | {UNKNOWN}
DOMAINS = {
    'BetBoom': 'betboom.ru betboom.bet betboom.com betboom-link.ru betboompass.com cyberbb.ru bbsport.su tennisbb.ru sportbb.site',
    'MagicDrop': 'magic-drop.win magicdrop.link',
    'DAST': 'dast.skin dast.cc dastskin.cc',
    'Upgrader': 'upgrader.art upgrader.vip upgrader.gg upgrader.pro upgrader.life upgrader.is upgrader.best upgrader.new upgrader.org upg.gg',
    'Caser': 'caser.to caser.one caser.gg caser.new casergg.com',
    '100Skins': '100skin.sh 100skins.com 100skins.gg',
    'DogDrop': 'dogdrop.io dogd.gg dogd.to',
    'HarryDropper': 'harrydropper.io',
    'Jabka': 'jabka.to jabka.skin playjabka.com jabka.link jabka.pro jabka.cc',
    'CS2Gold': 'cs2.gold cs2gld.com',
}
HOSTS = {host: brand for brand, domains in DOMAINS.items() for host in domains.split()}
LINK = re.compile(r'(?<![\w./@=-])(?:https?://)?((?:[\w-]+\.)+[\w-]+)(?![\w.-])', re.I)
QUERY = 'query($login:String!){user(login:$login){login description panels{... on DefaultPanel{linkURL description}}}}'


def classify(user):
    fields = [user.get('description')]
    for panel in user.get('panels') or []:
        if panel:
            fields.extend([panel.get('linkURL'), panel.get('description')])
    domains = {'.'.join(host.lower().split('.')[-2:])
               for field in fields if field for host in LINK.findall(field)}
    result = {HOSTS[d] for d in domains if d in HOSTS}
    if any(re.search(r'(?<![\w./@=-])(?:https?://)?click\.open-case-welcome\.com/MEfUKJ55(?=[?#\s]|$)', field)
           for field in fields if field):
        result.add('HarryDropper')
    if any(re.fullmatch(r'100skins?\.(?:[a-z]{2,63}|xn--[a-z0-9-]+)', d) for d in domains):
        result.add('100Skins')
    return result


def tracked(db):
    return {name for row in db.execute("SELECT name FROM channels WHERE platform='TWITCH'")
            if (name := row[0].strip().lower().lstrip('#@'))}


def catalog(db, *, manual=True):
    names = tracked(db)
    groups = {key: names.intersection(values) for key, values in BRANDS.items()}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='partner_profiles'").fetchone():
        for login, sites in db.execute('SELECT login, sites FROM partner_profiles'):
            if login in names:
                for key in sites.split():
                    if key in groups:
                        groups[key].add(login)
    if manual and db.execute("SELECT 1 FROM sqlite_master WHERE name='source_control'").fetchone():
        for login, sites in db.execute("""SELECT name,sites FROM channels JOIN source_control
                ON channels.id=channel_id WHERE platform='TWITCH' AND sites IS NOT NULL"""):
            login = login.strip().lower().lstrip('#@')
            for key, members in groups.items():
                if key in sites.split():
                    members.add(login)
                else:
                    members.discard(login)
    groups[UNKNOWN] = names.difference(*groups.values())
    return {key: sorted(values) for key, values in groups.items()}


async def refresh(db, session):
    db.execute('CREATE TABLE IF NOT EXISTS partner_profiles(login TEXT PRIMARY KEY, sites TEXT, checked INTEGER)')
    now = int(time.time())
    recent = {r[0] for r in db.execute('SELECT login FROM partner_profiles WHERE checked>?', (now-86400,))}
    pending = sorted(tracked(db) - recent)
    # Larger Twitch batches can return an incomplete set of partner panels.
    batch_size = 5
    for i in range(0, len(pending), batch_size):
        if i:
            await asyncio.sleep(2)
        batch = pending[i:i+batch_size]
        queries = [{'query': QUERY, 'variables': {'login': name}} for name in batch]
        async with session.post('https://gql.twitch.tv/gql', headers={'Client-Id':'kimne78kx3ncx6brgo4mv6wki5h1ko'},
                                json=queries, timeout=15) as response:
            response.raise_for_status()
            results = await response.json()
        if not isinstance(results, list):
            raise ValueError('Unexpected Twitch response')
        rows = []
        for name, result in zip(batch, results):
            user = (result.get('data') or {}).get('user')
            if (result.get('errors') or not user or user.get('login','').lower() != name
                    or not isinstance(user.get('panels'), list)):
                continue
            rows.append((name, ' '.join(sorted(classify(user))), now))
        with db:
            db.executemany('INSERT OR REPLACE INTO partner_profiles VALUES(?,?,?)', rows)


async def worker(db, session):
    while True:
        try:
            await refresh(db, session)
        except Exception as exc:
            logging.warning('Partner profile refresh failed: %s', type(exc).__name__)
        await asyncio.sleep(600)
