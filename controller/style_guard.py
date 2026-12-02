"""Deterministic output gate for Fabula's language red lines.

Prompt rules are advisory; this module is the last check before a reply is
split and sent.  It performs only safe, local rewrites and reports phrases that
need one bounded model rewrite.  It never calls a model itself.
"""
import re

# "不是A，而是B" etc.  Only the positive clause survives; keeping the
# negation would preserve the exact habit the rule forbids.
BINARY_RULES = (
    ('binary_that_plain', re.compile(
        r'那不是(?P<a>[^，。！？!?\n]{1,40}?)(?:，|,)?(?:那是|而是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_that', re.compile(
        r'那不是[^，。！？!?\n]{1,40}[，,](?:那是|而是|是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_rather_plain', re.compile(
        r'与其说(?:是)?(?P<a>[^，。！？!?\n]{1,40}?)(?:，|,)?(?:不如说|不如)(?:是)?(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_rather', re.compile(
        r'与其说是[^，。！？!?\n]{1,40}[，,](?:不如说是|不如说|不如)?(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_only_plain', re.compile(
        r'没有(?P<a>[^，。！？!?\n]{1,40}?)(?:，|,)?(?:只有|而是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_only', re.compile(
        r'没有[^，。！？!?\n]{1,40}[，,](?:只有|而是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_not_but_plain', re.compile(
        r'(?P<subject>我|你|他|她|它|我们|你们|他们|她们|这|那)?并非'
        r'[^，。！？!?\n]{1,40}[，,](?:而是|是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_not_but_no_comma', re.compile(
        r'(?P<subject>我|你|他|她|它|我们|你们|他们|她们|这|那)?并非'
        r'(?P<a>[^，。！？!?\n]{1,40}?)(?:而是|是)(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_not_but_no_comma', re.compile(
        r'(?P<subject>我|你|他|她|它|我们|你们|他们|她们|这|那)?不是'
        r'(?P<a>[^，。！？!?\n]{1,40}?)而是(?P<target>[^。！？!?\n]{1,100})')),
    ('binary_not_but', re.compile(
        r'(?P<subject>我|你|他|她|它|我们|你们|他们|她们|这|那)?不是'
        r'[^，。！？!?\n]{1,40}[，,]而是(?P<target>[^。！？!?\n]{1,100})')),
)


def _binary_replacement(match):
    target = match.group('target').strip()
    subject = (match.groupdict().get('subject') or '').strip()
    if subject in ('这', '那'):
        return target
    if subject and not target.startswith(subject):
        return subject + target
    return target

HALF_CLASSICAL = (
    (re.compile('哪有半分'), '哪有一点'),
    (re.compile('方才'), '刚才'),
    (re.compile('这会儿'), '现在'),
    (re.compile('偏生'), '偏偏'),
    (re.compile('终究'), '最后'),
    (re.compile('大抵'), '大概'),
    (re.compile('半分'), '一点'),
    (re.compile('硬撑着'), '嘴硬'),
)

SOFT_PHRASES = (
    '说白了', '老实说', '有一说一', '某种意义上', '本质上',
    '退一步讲',
)
# "讲真" is filler only before punctuation/space; 讲真话/讲真心话 must survive.
SOFT_PATTERNS = (
    re.compile(r'讲真(?:的)?(?=[，,。！？!?…、；;：:\s]|$)'),
)

COLD_ACTION_PAREN = re.compile(
    r'[（(][^）)\n]{0,60}(?:嘴角抽了抽|视线移开半寸|指尖微顿|沉默两秒)[^）)\n]{0,60}[）)]')
COLD_ACTION_WORDS = ('嘴角抽了抽', '视线移开半寸', '指尖微顿', '沉默两秒')
# Trailing cat-girl filler copied from other group bots; ignore real nouns/verbs like 猫咪/猫叫.
CAT_PARTICLE = re.compile(
    r'(?<![猫喵喊叫说学唱打听])喵+(?:[~～!！]+(?=[，,。！？?!…\n\s]|$)|(?=[，,。！？?!…\n]|$|\s+[\u4e00-\u9fff]))')

HARD_PATTERNS = (
    ('recognize_full', re.compile('我认栽')),
    ('recognize_bo', re.compile('这波我认')),
    ('recognize_loss', re.compile('我认输')),
    ('recognize_plant', re.compile('认栽')),
    ('recognize_le', re.compile(r'(?<![承确公默])认了(?=[，。！？!?…、\s]|$)')),
    ('recognize_single', re.compile(r'我认(?=[，。！？!?…、\s]|$)')),
    ('pick_words', re.compile('这话我不接')),
    ('pick_topic', re.compile('这茬我不接')),
    ('pick_pot', re.compile('这锅我不接')),
    ('pick_job', re.compile('这活儿我不接')),
    ('pick_single', re.compile('我不接')),
    ('pick_cannot', re.compile('接不住')),
    ('admit_loss', re.compile('算我输')),
    ('hold_self', re.compile('是我撑着说的')),
    ('hold_word', re.compile('撑着说的')),
    ('role_hijack_miss', re.compile('本小姐')),
    ('role_hijack_snail', re.compile('本蜗牛')),
    ('role_hijack_cat', re.compile('本猫')),
    ('referee_stamp', re.compile(r'你这波操作|这波总结|总结我盖章|我盖章|盖章认证')),
)

SAFE_REPLACEMENTS = (
    (re.compile('我认栽'), '好嘛，刚才那句不算数'),
    (re.compile('这波我认'), '好嘛，刚才那句不算数'),
    (re.compile('我认输'), '好嘛，你赢了'),
    (re.compile('我认了'), '好嘛，刚才那句不算数'),
    (re.compile(r'我认(?=[，。！？!?…、\s]|$)'), '好嘛，刚才那句不算数'),
    (re.compile(r'(?<![承确公默])认了(?=[，。！？!?…、\s]|$)'), '好嘛，刚才那句不算数'),
    (re.compile('认栽'), '好嘛，刚才那句不算数'),
    (re.compile('这话我不接'), '这个我真不知道说什么好'),
    (re.compile('这茬我不接'), '这个我真不知道说什么好'),
    (re.compile('这锅我不接'), '这个我真不知道说什么好'),
    (re.compile('这活儿我不接'), '这个我真不知道说什么好'),
    (re.compile('我不接'), '这个我真不知道说什么好'),
    (re.compile('接不住'), '这个我真不知道说什么好'),
    (re.compile('算我输'), '好嘛，你赢了'),
    (re.compile('是我撑着说的'), '刚才就是嘴硬一下嘛'),
    (re.compile('撑着说的'), '刚才就是嘴硬一下嘛'),
    (re.compile('算你狠'), '哼，你厉害'),
    (re.compile('算你厉害'), '哼，你厉害'),
    (re.compile('气笑了'), '真是拿你没办法'),
    (re.compile('你这波操作'), '你这话'),
    (re.compile('这波总结'), '这几句'),
    (re.compile('总结我盖章|我盖章|盖章认证'), '说得挺对'),
    (re.compile('本小姐|本蜗牛|本猫'), '我'),
    (re.compile('逻辑满分'), '说得挺清楚'),
    (re.compile('没毛病'), '挺对的'),
    (re.compile('合理但不多'), '有点道理'),
    (re.compile('倒也不是'), '也不是'),
    (re.compile('怎么不算呢'), '当然算'),
)


def _clean(text):
    value = re.sub(r'[ \t]{2,}', ' ', text)
    value = re.sub(r'[，,]{2,}', '，', value)
    value = re.sub(r'[，,、；;：:]+(?=[。！？!?])', '', value)
    value = re.sub(r'^[，,、；;：:\s]+', '', value)
    value = re.sub(r'[，,、；;：:\s]+$', '', value)
    value = re.sub(r'(?:(?:哼，)?你厉害)[，,、；;：:\s]+(?:哼，)?你厉害', '哼，你厉害', value)
    value = re.sub(r'\n{2,}', '\n', value)
    value = re.sub(r'^[。！？!?]+$', '', value)
    return value.strip()


def _local(text, labels=None):
    value = text
    for name, pattern in BINARY_RULES:
        updated, count = pattern.subn(_binary_replacement, value)
        if count:
            value = updated
            if labels is not None:
                labels.append(name)
    for pattern, replacement in HALF_CLASSICAL:
        value = pattern.sub(replacement, value)
    value = COLD_ACTION_PAREN.sub('', value)
    for word in COLD_ACTION_WORDS:
        value = value.replace(word, '')
    for phrase in SOFT_PHRASES:
        value = value.replace(phrase, '')
    for pattern in SOFT_PATTERNS:
        value = pattern.sub('', value)
    updated, cat_count = CAT_PARTICLE.subn('', value)
    if cat_count:
        value = updated
        if labels is not None:
            labels.append('cat_particle')
    # A ban list is not a license to invent new flavor text; only remove
    # sentence glue left behind by the local rewrite.
    return _clean(value)


def analyze(text):
    """Return the locally repaired text plus identifiers still needing a model."""
    if not isinstance(text, str) or not text:
        return dict(text=text, changed=False, local_labels=[], hard=[])
    labels = []
    repaired = _local(text, labels)
    hard = [name for name, pattern in HARD_PATTERNS if pattern.search(repaired)]
    return dict(text=repaired, changed=repaired != text, local_labels=labels, hard=hard)


def _safe(text):
    for pattern, replacement in SAFE_REPLACEMENTS:
        text = pattern.sub(replacement, text)
    return text


def finalize(text):
    """Last resort: guarantee no hard phrase survives, even without a model."""
    if not isinstance(text, str) or not text:
        return text
    value = _safe(_local(text))
    remaining = [pattern for _, pattern in HARD_PATTERNS if pattern.search(value)]
    if remaining:
        pieces = re.split(r'(?<=[。！？!?])', value)
        value = ''.join(piece for piece in pieces
                        if not any(pattern.search(piece) for pattern in remaining))
    return _clean(value)


def finalize_result(result):
    value = dict(result or {})
    text = finalize(str(value.get('text') or ''))
    value['text'] = text
    if not text and value.get('kind') in ('chat', 'discussion', 'clarify', 'knowledge'):
        value['kind'] = 'silent'
        value['links'] = []
    return value
