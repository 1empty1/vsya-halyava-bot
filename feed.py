"""HTML posts for the Telegram feed and the opt-in router."""
import re
from html import escape

MD = re.compile(r'MD-[A-Z0-9*?]{4}(?:-[A-Z0-9*?]{4}){2}', re.I)
CASE = re.compile(r'https?://(?:www\.)?magic-drop\.win/case/[\w-]+(?:\?[^\s)]+)?', re.I)


def title(line):
    line = CASE.sub('', line).replace('()', '').strip()
    line = re.sub(r'^[^\w]+|^\d+[.)]\s*', '', line).strip()
    head = re.split(r'\s+(?:за|от)\s*\d|\s*[-–—|]\s*\d|\s*\(|\s*[:–—]\s*', line, 1, flags=re.I)[0]
    marked = re.search(r'\bкейс\b', head, re.I)
    if not marked and not re.search(r'\s+за\s*\d', line, re.I):
        return None
    head = re.sub(r'^(?:промо(?:код)?\s+на\s+)?кейс\s+|\s+кейс$', '', head.strip(' -'), flags=re.I)
    head = head.strip(' «»"“”')
    if re.fullmatch(r'[^\W\d_][\w .-]{1,45}', head) and not re.search(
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
    for line in lines + prior[-3:][::-1]:
        links = CASE.findall(line)
        if len(links) == 1:
            raw = links[0]
            label = labels.get(raw, '').strip()
            if label.lower() in ('тут','здесь','ссылка','кейс','открыть'):
                label = ''
            return label or title(line), raw
        name = title(line)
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
    if platform == 'TWITCH':
        return '🟣 Twitch · ' + anchor(name, 'https://twitch.tv/' + str(name))
    return '✈️ Telegram · ' + anchor(name, url)


def raffle(site, url, platform, name, origin=None):
    wheel = site == 'BetBoom'
    heading = '🎡 <b>BetBoom · Колесо фрибетов</b>' if wheel else f'🎁 <b>{site} · Розыгрыш</b>'
    action = 'Крутить колесо' if wheel else 'Участвовать в розыгрыше'
    return heading + '\n' + source(platform, name, origin) + '\n\n🔗 ' + anchor(action, url)


def promo_block(code, name=None, url=None, resolved=None):
    prefix = '📦 ' + anchor(name, url) + '\n' if name else ''
    line = '🔑 <code>' + escape(code) + '</code>'
    if resolved and resolved != code:
        line += ' → <code>' + escape(resolved) + '</code>'
    return prefix + line


def magic_post(platform, name, origin, blocks, note='', logs=None):
    text = '🪄 <b>MagicDrop · Промокоды</b>\n' + source(platform, name, origin)
    text += '\n\n' + '\n\n'.join(blocks)
    if note:
        text += '\n\n' + escape(note)
    if origin:
        text += '\n' + anchor('Оригинал публикации →', origin)
    if logs:
        text += '\n' + anchor('История чата →', logs)
    return text


def parse_queue(message):
    # Pending messages from earlier releases are already plain text.
    from telethon.extensions.html import parse
    return parse(message) if message.startswith('🎁 <b>') else (message, [])
