"""HTML posts for the Telegram feed and the opt-in router."""
import re
from html import escape

MD = re.compile(r'MD-[A-Z0-9*?]{4}(?:-[A-Z0-9*?]{4}){2}', re.I)
CASE = re.compile(r'https?://(?:www\.)?magic-drop\.win/case/[\w-]+(?:\?[^\s)]+)?', re.I)


# Verified labels from earlier MagicDrop posts. Unknown slugs stay readable and clickable.
CASE_NAMES = {
    'bloody': 'Кровавый Кейс', 'team_spirit_dota': 'Team Spirit DOTA',
    'team_spirit_zhab': 'Жаб Жабыч', 'restricted': 'Запрещенное', 'nuclear': 'Ядерный',
    'map_cache': 'Cache', 'neo': 'Нео', 'glove_formula': 'Формула Перчаток',
    'desert_case': 'Пустынный Кейс', 'emperor': 'Императорский Кейс',
    'map_cobblestone': 'Cobblestone', 'beast': 'Звериный', 'admin': 'Админ',
}
CONDITION = re.compile(r'\b(?:депозит\w*|деп(?:а|у|ом)?|активаци\w*|пополнени\w*|минимальн\w*|сумм[аы]|промокод\w*|услови[еяй])\b', re.I)


def magic_label(url, label=None):
    label = (label or '').strip()
    if (label and len(label) <= 64 and not CONDITION.search(label) and '://' not in label
            and label.lower() not in ('тут','здесь','ссылка','кейс','открыть','перейти','нажми')):
        return label
    slug = url.split('?',1)[0].rstrip('/').rsplit('/',1)[-1].lower()
    return CASE_NAMES.get(slug) or re.sub(r'[_-]+',' ',slug).strip().capitalize() or 'Открыть кейс'


def title(line):
    quoted = re.search(r'\b(?:кейс|мем на)\s*[«“"]([^"”»\n]{1,60})["»”]', line, re.I)
    if quoted and not CONDITION.search(quoted[1]):
        return quoted[1].strip()
    line = CASE.sub('', line).replace('()', '').strip()
    line = re.sub(r'^[^\w]+|^\d+[.)]\s*', '', line).strip()
    head = re.split(r'\s+(?:за|от)\s*\d|\s*[-–—|]\s*\d|\s*\(|\s*[:–—]\s*', line, 1, flags=re.I)[0]
    marked = re.search(r'\bкейс\b', head, re.I)
    if not marked and not re.search(r'\s+за\s*\d', line, re.I):
        return None
    head = re.sub(r'^(?:промо(?:код)?\s+на\s+)?кейс\s+|\s+кейс$', '', head.strip(' -'), flags=re.I)
    head = head.strip(' «»"“”')
    if not CONDITION.search(head) and re.fullmatch(r'[^\W\d_][\w .-]{1,45}', head) and not re.search(
            r'\b(?:депозит|деп|активаций|промо|промокод|кейс|пополнение|magic[\s-]*drop)\b', head, re.I):
        return head
    return None


def magic_case(text, code, labels):
    """Prefer same-line evidence, then a nearby heading before this code only."""
    match = re.search(re.escape(code), text, re.I)
    if not match:
        return None, None
    before = MD.split(text[:match.start()])[-1].split('\n')
    after = MD.split(text[match.end():])[0].split('\n')[0]
    lines = [after, before[-1]]
    prior = [line for line in before[:-1] if line.strip()]
    if MD.search(text[:match.start()]) and prior and prior[0] == before[0]:
        prior.pop(0)
    name = None
    for line in lines + prior[-3:][::-1]:
        links = CASE.findall(line)
        name = name or title(line)
        if len(links) == 1:
            raw = links[0]
            return magic_label(raw, labels.get(raw) or name), raw
    if name:
        return name, None
    return None, None


def hint(text):
    if re.search(r'(?:часть|символ|цифр|букв|подсказ|зв[её]зд|окончани|код)[^\n]{0,50}на стрим', text, re.I):
        return 'Подсказка на стриме'
    if re.search(r'на (?:фот|картин|скрин)', text, re.I):
        return 'Подсказка на картинке'
    if re.search(r'в коммент|в комментари|в коммах', text, re.I):
        return 'Подсказка в комментариях'
    return 'Часть кода скрыта'


def anchor(label, url):
    label = escape(str(label))
    return f'<a href="{escape(url, quote=True)}">{label}</a>' if url else label


def source(platform, name, url=None):
    name = ' '.join(str(name).split())
    if platform == 'YOUTUBE':
        return '🔴 YouTube · ' + anchor(name, url)
    if platform == 'VK':
        return '🔵 VK · ' + anchor(name, 'https://vk.com/' + name if re.fullmatch(r'[\w.\-]+',name) else url)
    if platform == 'KICK':
        return '🟢 Kick · ' + anchor(name, 'https://kick.com/' + name)
    if platform == 'TWITCH':
        return '🟣 Twitch · ' + anchor(name, 'https://twitch.tv/' + str(name))
    return '✈️ Telegram · ' + anchor(name, url)


def raffle_site(site):
    return {'betboom': 'BetBoom', 'harrydropper': 'HarryDropper'}.get(site, site.capitalize())


def raffle(site, url, platform, name, origin=None):
    wheel = site == 'BetBoom'
    heading = '🎡 <b>BetBoom · Колесо фрибетов</b>' if wheel else f'🎁 <b>{site} · Розыгрыш</b>'
    action = 'Крутить колесо' if wheel else 'Участвовать в розыгрыше'
    return heading + '\n' + source(platform, name, origin) + '\n\n🔗 ' + anchor(action, url)


def promo_block(code, name=None, url=None, resolved=None, terms=''):
    if url and CASE.fullmatch(url):
        name = magic_label(url, name)
    prefix = '📦 ' + anchor(name, url) + '\n' if name else ''
    line = '🔑 <code>' + escape(code) + '</code>'
    if resolved and resolved != code:
        line = '🔑 <code>' + escape(resolved) + '</code>'
    if terms:
        line += '\n💳 ' + escape(terms)
    return prefix + line


def magic_post(platform, name, origin, blocks, note='', logs=None, site='MagicDrop', solved=False):
    icon = {'MagicDrop':'🪄', 'Jabka':'🐸', 'DAST.SKIN':'🎮'}[site]
    label = 'Промокоды'
    if solved:
        icon, label = '🔓', 'Код расшифрован'
    channel = re.sub(r'/\d+$', '', origin) if origin and re.match(r'https://t\.me/\w+/\d+$',origin) else origin
    text = f'{icon} <b>{site} · {label}</b>\n' + source(platform, name, channel)
    text += '\n\n' + '\n\n'.join(blocks)
    if note:
        text += '\n\n' + escape(note)
    if origin:
        text += '\n\n' + anchor('Оригинал публикации →', origin)
    if logs:
        text += '\n' + anchor('История чата →', logs)
    return text


def magic_delivery_key(text):
    """Use the visible Telegram text, identical before sending and on group echo."""
    if text.startswith(('🪄 MagicDrop · Промокоды\n', '🔓 MagicDrop · Код расшифрован\n')):
        return 'magic-text:' + ' '.join(text.split())
    return None


def parse_queue(message):
    # Pending messages from earlier releases are already plain text.
    from telethon.extensions.html import parse
    return parse(message) if message.startswith('🎁 <b>') else (message, [])


def hint_note(text):
    label = hint(text)
    return {'Подсказка на стриме':'🟣', 'Подсказка в комментариях':'💬',
            'Подсказка на картинке':'📷', 'Часть кода скрыта':'❓'}[label] + ' ' + label


def raffle_posts(items, platform, name, origin=None):
    pair = [r for r in items if r['site'] in ('Upgrader', 'Caser')]
    if len({r['site'] for r in pair}) == 2:
        lines = ['🎁 <b>Розыгрыши</b>\n' + source(platform, name, origin)]
        for r in pair:
            icon = '⚡' if r['site'] == 'Upgrader' else '🎯'
            lines.append(f"{icon} <b>{r['site']}</b>\n" + anchor('Участвовать в розыгрыше →', r['url']))
        yield '\n\n'.join(lines)
        items = [r for r in items if r not in pair]
    for item in items:
        yield raffle(item['site'], item['url'], platform, name, origin)


def personal_raffles(message):
    """Recover each section from Telegram's UTF-16 link offsets for opt-in delivery."""
    text = message['text']
    encoded = text.encode('utf-16-le')
    links = {}
    for entity in message.get('entities', []):
        if entity.get('type') != 'text_link':
            continue
        pos = entity['offset'] * 2
        i = len(encoded[:pos].decode('utf-16-le'))
        links[i] = entity['url']
    source_line = text.splitlines()[1] if len(text.splitlines()) > 1 else ''
    platform, _, name = source_line.partition(' · ')
    start = text.index('\n') + 1 + len(platform) + 3
    sections = {}
    for m in re.finditer(r'^(?:⚡|🎯) (Upgrader|Caser)\n', text, re.M):
        url = links.get(m.end())
        if url:
            site = m[1]
            sections.setdefault(site.lower(), []).append({'site':site, 'url':url})
    if set(sections) != {'upgrader','caser'}:
        raise ValueError('Missing combined raffle links')
    return {key:'\n\n'.join(raffle_posts(items, 'KICK' if 'Kick' in platform else 'TWITCH' if 'Twitch' in platform else 'TELEGRAM',
                                         name, links.get(start))) for key,items in sections.items()}


_PERIOD = r'за\s+(?:последни[ехй]\s+)?(\d{1,2})\s+(?:последни[ехй]\s+)?(дня|дней|день|дн\.?|часа?|часов|суток|сутки)'
_AMOUNT = r'(\d{1,3}(?:[ \u00a0]\d{3})+|\d{1,7})(?:\s*)(руб(?:лей|ля|ль)?|р\.?|₽|\$|usd)?(?!\d|\s*%)'
_DEPOSIT = r'\bдеп(?:озит(?:а|ов|у|е)?|а|у)?\b'


def conditions(line):
    """Return only explicit amounts, periods and activation counts, never the case price."""
    line = ' '.join(line.lower().split())
    line = re.sub(r'\+\s*\d+\s*%?\s*к\s+деп\w*', '', line)
    period = re.search(_PERIOD, line)
    without_time = re.sub(_PERIOD, ' ', line)
    amount = re.search(_DEPOSIT + r'[\s:–—-]*(?:(?:на|от|в размере|суммой)\s+)?' + _AMOUNT, without_time)
    if not amount:
        amount = re.search(r'(?<![+\w])' + _AMOUNT + r'\s*' + _DEPOSIT, without_time)
    if not amount and period and re.search(r'кейс\s*[«“"]',line):
        amount = re.search(r'\(\s*' + _AMOUNT + r'(?=\s*за )', line)
    deposit = ''
    if amount:
        number, currency = amount.groups()
        value = int(number.replace(' ', ''))
        if value:
            unit = ' $' if currency in ('$', 'usd') else ' ₽' if currency else ''
            deposit = f'{value:,}'.replace(',', ' ') + unit
            if not unit:
                deposit = 'Депозит ' + deposit
            if period:
                deposit += f' за {period[1]} {period[2]}'
    activation = re.search(r'\b(\d{1,5})\s+активаци(й|я|и)\b',line)
    return deposit, activation[0] if activation else ''


def code_terms(text, code):
    matches = list(MD.finditer(text))
    for i, match in enumerate(matches):
        if match.group().upper() != code.upper():
            continue
        left = text[matches[i-1].end() if i else 0:match.start()]
        if i:
            left = left.partition('\n')[2]
        right = text[match.end():matches[i+1].start() if i+1 < len(matches) else None]
        if i+1 < len(matches):
            right = right.partition('\n')[0]
        region = ' '.join([x for x in left.splitlines() if x.strip()][-3:] + right.splitlines()[:3])
        deposit, count = conditions(region)
        if not deposit and len(matches)>1:
            header = text[:matches[0].start()].splitlines()
            if header and re.match(r'^\s*минимальн\w+ (?:сумма )?депозит',header[0],re.I):
                if not any(_DEPOSIT_RE.search(line) for line in text.splitlines()[1:]):
                    deposit = conditions(header[0])[0]
        return ' · '.join(filter(None,(deposit,count)))
    return ''


_DEPOSIT_RE = re.compile(_DEPOSIT,re.I)


def caption_terms(caption, name):
    if not name:
        return ''
    lines = [line for line in caption.splitlines() if re.match(
        r'^\s*\d+[.)]\s*кейс\s+' + re.escape(name) + r'\s*\(', line, re.I)]
    return ' · '.join(filter(None,conditions(lines[0]))) if len(lines)==1 else ''

def telegram_link(username, chat_id, post_id):
    if username:
        return f'https://t.me/{username}/{post_id}'
    if str(chat_id).startswith('-100'):
        return f'https://t.me/c/{str(chat_id)[4:]}/{post_id}'
    return None


def group_codes(codes, site_for):
    labels = {'MAGIC DROP':'MagicDrop', 'JABKA':'Jabka', 'DAST.SKIN':'DAST.SKIN'}
    groups = {}
    for code in codes:
        groups.setdefault(labels[site_for(code)], []).append(code)
    return groups.items()
