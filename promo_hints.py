"""Conservative natural-language replacements for masked promo characters."""
import re

_NUMBER_WORDS = {
    'ноль': '0', 'нуль': '0', 'один': '1', 'одна': '1', 'два': '2', 'две': '2',
    'три': '3', 'четыре': '4', 'пять': '5', 'шесть': '6', 'семь': '7',
    'восемь': '8', 'девять': '9',
}
_NUMBER = '|'.join(sorted(_NUMBER_WORDS, key=len, reverse=True))
_HINTS = (
    re.compile(r'(?<!\w)([*?_])\s*[=:—-]\s*([A-Z0-9])(?!\w)', re.I),
    re.compile(r'вместо\s+([*?_])\s*(?:[,:—-]\s*)?(?:цифр[ауы]?\s+)?(' + _NUMBER + r'|[0-9])(?!\w)', re.I),
)

def resolve_masked_promo(text, code):
    """Resolve a placeholder only from an unambiguous hint on its code line."""
    if not code or not any(mark in code for mark in '*?_'):
        return code
    normalized = (text or '').replace('`', '')
    candidates = []
    for line in normalized.splitlines():
        if code.casefold() not in line.casefold():
            continue
        for pattern in _HINTS:
            for match in pattern.finditer(line):
                mark, value = match.group(1), match.group(2).upper()
                if pattern is _HINTS[1] and re.match(r'\s*(?:или|либо)\s*(?:цифр[ауы]?\s+)?(?:' + _NUMBER + r'|[0-9])\b', line[match.end():], re.I):
                    continue
                value = _NUMBER_WORDS.get(value.casefold(), value)
                if mark in code and len(value) == 1 and value.isascii() and value.isalnum():
                    candidates.append((mark, value))
    result = code
    for mark in set(code) & set('*?_'):
        values = {value for key, value in candidates if key == mark}
        if len(values) == 1:
            result = result.replace(mark, values.pop())
    return result
