"""Recognize public giveaway URLs without following advertising redirects."""
import re
from urllib.parse import parse_qs, urlencode

LINK = re.compile(
    r'(?<![\w./@=-])(?:https?://)?(?:www\.)?harrydropper\.io/giveaway/'
    r'([0-9]{1,20})/?(?=$|[\s?#,;:!)\]>"\x27*<|»]|[.](?![\w./]))'
    r'(?:\?([^\s#<>"\x27)\]*|»]*))?', re.I)


def giveaways(text):
    seen = set()
    for match in LINK.finditer(text):
        code = match[1].lstrip('0')
        if not code or code in seen:
            continue
        seen.add(code)
        url = 'https://harrydropper.io/giveaway/' + code
        query = (match[2] or '').rstrip('.,;:!')
        author = parse_qs(query).get('from', [''])[0]
        if author and len(author) <= 128 and author.isprintable():
            url += '?' + urlencode({'from': author})
        yield 'harrydropper', code, url
