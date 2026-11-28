"""One source of truth for the current role name.

The Markdown heading is authoritative. Known legacy card names are kept only so
those separate cards still resolve to their own short names; the active card and
any renamed card resolve from the heading. Renaming a card writes the heading,
so every consumer reads the new name without another mapping table.
"""
import re
import threading
import time

KNOWN_LEGACY_NAMES = ('小鲸鱼', '小肥鱼', 'Claude', 'GPT')
# Historical names kept only as compatibility prefixes in command parsers. They
# never wake the bot; wake detection uses the current card name alone.
LEGACY_ADDRESS_NAMES = ('星糖', '小鲸鱼', '小肥鱼', '小克', '克劳德', 'Claude', '肥鱼', '小菲')
CARD_TITLE_HINTS = ('人格卡', '角色卡')
DEFAULT_FALLBACK = '未命名'
MAX_NAME_CHARS = 24
_CACHE_SECONDS = 5.0
_CACHE = {'value': '', 'at': 0.0, 'lock': threading.Lock()}


def clean_name(value, fallback=''):
    text = str(value or '').strip()
    text = text.strip('"\'“”‘’「」')
    text = re.sub(r'\s+', ' ', text)
    if not 1 <= len(text) <= MAX_NAME_CHARS:
        return fallback
    if re.search(r'[\r\n\x00-\x1f]|https?://|@\d{5,}', text, re.I):
        return fallback
    return text


def is_legacy_name(value):
    folded = str(value or '').strip().casefold()
    return bool(folded) and folded in {name.casefold() for name in KNOWN_LEGACY_NAMES}


def name_from_prompt(prompt, fallback=''):
    heading = ''
    for line in str(prompt or '').splitlines():
        if line.startswith('# ') and line[2:].strip():
            heading = line[2:].strip().rstrip('#').strip()
            break
    # Long descriptive headings such as "Claude 娘 · 人格卡 V1.1" keep their
    # short role name; a renamed card uses the written heading verbatim.
    if any(hint in heading for hint in CARD_TITLE_HINTS):
        for known in KNOWN_LEGACY_NAMES:
            if known.casefold() in heading.casefold():
                return known
    return clean_name(heading, fallback)


def strip_leading(text, names):
    value = str(text or '').strip()
    values = []
    for name in names or ():
        name = clean_name(name)
        if name and name not in values:
            values.append(name)
    if not values:
        return value
    pattern = re.compile(r'^@?(?:(?:' + '|'.join(re.escape(name) for name in values)
                         + r')[，,:：\s]*)+', re.I)
    return pattern.sub('', value)


def invalidate():
    with _CACHE['lock']:
        _CACHE['value'] = ''
        _CACHE['at'] = 0.0


def current_name(fallback=DEFAULT_FALLBACK):
    """Resolve the active persona card name from the catalog (best effort)."""
    now = time.monotonic()
    with _CACHE['lock']:
        cached, stamp = _CACHE['value'], _CACHE['at']
    if cached and now - stamp < _CACHE_SECONDS:
        return cached
    value = ''
    try:
        from . import mcp_chat_prompts as prompts
        pid = prompts.default_persona_id()
        if pid:
            catalog = prompts.persona_catalog()
            row = next((item for item in catalog['personas'] if item['id'] == pid), None)
            if row:
                value = name_from_prompt(row.get('prompt', ''), '')
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        value = ''
    if value:
        with _CACHE['lock']:
            _CACHE['value'] = value
            _CACHE['at'] = now
        return value
    return fallback


def address_names(primary=''):
    """Names accepted as a call/command prefix.

    The current card name comes first. Historical names remain only so older
    admin commands and search phrasings stay parseable during a rename.
    """
    names = []
    value = clean_name(primary)
    if not value:
        value = current_name('')
    if value:
        names.append(value)
    for name in LEGACY_ADDRESS_NAMES:
        if name not in names:
            names.append(name)
    return names
