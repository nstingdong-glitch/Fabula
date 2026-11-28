"""Context-aware, local triage for one optional conversational rewrite.

Overlap is evidence for a review, never a banned word or an instruction to
delete text. The model still decides what the exchange needs. No provider,
storage or transport is used here.
"""
import re
import unicodedata
from difflib import SequenceMatcher


GUIDANCE = '''先结合最近的真实交流，弄清谁在对谁说话、正在接哪件事；图片和视频按实际读到的内容理解，未读到时不猜。
分清谁的动作和感受，不把别人的叙述当成自己的经历；其他群或私聊没有出现在可核实的上下文里，就不代为确认。
按群聊当下节奏自然参与（L0冷静沉默 / L1轻贴表情或单发贴合的本地表情图 / L2 4-18字短句接梗并可配一张表情图 / L3正常聊几句 / L4认真探讨）；确实想知道才追问，没必要插话时可以安静听着，日常闲聊说完就收、不强迫反问。认真话题就认真回应。
单发图片、动画表情或QQ表情却无明确文字问题时，按第一反应简短回一句（如笑死/好可爱/?）、配一张贴合的本地表情图、轻贴表情或沉默，不过度解析背后含义。
历史用于延续事实和关系；不照搬旧句式、不连续复读相同口癖（如连用波浪号“～”）。语气自然即可，不必每句都卖萌、总结或表现成长。'''


def anti_echo_throttle(recent_replies):
    """Return a concise anti-repetition nudge when recent bot replies overuse tildes or openings."""
    items = [str(x or '').strip() for x in (recent_replies or ()) if str(x or '').strip()][-4:]
    if not items:
        return ''
    hints = []
    tail = items[-3:]
    if sum(1 for x in tail if '～' in x or '~' in x) >= 2:
        hints.append('你最近连续多次使用波浪号“～/~”，本句请干脆一点，不要再带波浪号。')
    if any(re.match(r'^主人[，,、\s]*(?:这|你这)', x) for x in tail):
        hints.append('你刚用过“主人这……”开头，本句请换个自然切入方式，别套相同开头。')
    prefixes = [_fold(x)[:3] for x in items if len(_fold(x)) >= 3]
    if len(prefixes) >= 2 and any(prefixes.count(p) >= 2 for p in prefixes):
        hints.append('最近几条回复开头句式有些重复，本句换一个说法或直接给结论。')
    return ' '.join(hints)


def _fold(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', str(text or '')).casefold()
                   if c.isalnum())


def preserve_requested_text(source):
    """Positive output instructions override style; '不要复述' is not one."""
    source = str(source or '')
    for match in re.finditer(r'原样|逐字|只回复|只输出|照抄|(?:请|帮我|给我)(?:再)?复述|^复述', source[:300]):
        prefix = source[max(0, match.start() - 8):match.start()]
        if not re.search(r'不要|别|禁止|不许|无需|不用', prefix):
            return True
    return False


def _text_task(source):
    return bool(re.search(r'翻译|改写|润色|总结|概括|引用|解释.{0,12}(?:意思|含义)|是什么意思',
                          str(source or '')[:120]))


def _lead(text):
    match = re.match(r'\s*(.+?)([，,。.!！?？；;：:\n…]+|$)', str(text or ''), re.S)
    return (match.group(1), match.group(2)) if match else ('', '')


_CLARIFY_FILLERS = frozenset({
    '怎么', '什么', '哪个', '哪家', '哪种', '一下', '说说', '告诉', '还是',
    '请问', '是不是', '到底', '你们', '咱们', '我们', '先说', '可以', '吗呀',
})
_GENERIC_CLARIFY_NOUNS = frozenset({'意思', '东西', '事情', '时候', '地方', '样子', '问题'})
_ASK_TARGET_RE = re.compile(
    r'(?:哪个|哪种|哪家|什么)([\u4e00-\u9fffA-Za-z0-9]{1,6}?)(?=[呀啊呢嘛啦吧哦哇吗]|$|[，,。！？?!\s])'
)
_CLARIFY_HINT_RE = re.compile(r'[?？]|(?:哪个|哪种|哪家|什么|先说(?:一?下|清楚)|告诉我)')
_META_AI_LEAK_RE = re.compile(
    r'(?:同款芯片|同一颗芯片|一个厂里出来的|(?:deepseek|glm)(?:内)?味|系统提示词|底层模型|模型权重)',
    re.I,
)


def _question_bigrams(text):
    clauses = [c for c in re.split(r'[。！？!?\n]+', str(text or '')) if c.strip()]
    asked = ' '.join(c for c in clauses if _CLARIFY_HINT_RE.search(c))
    folded = _fold(asked)
    return {folded[i:i + 2] for i in range(max(0, len(folded) - 1))} - _CLARIFY_FILLERS


def _has_repeated_clarify(text, recent):
    if not recent or not _CLARIFY_HINT_RE.search(text):
        return False
    targets = {
        m.group(1) for m in _ASK_TARGET_RE.finditer(text)
        if len(m.group(1)) >= 2 and m.group(1) not in _GENERIC_CLARIFY_NOUNS
    }
    cur_grams = _question_bigrams(text)
    similar_turns = 0
    for previous in list(recent or ())[-4:]:
        prev_str = str(previous or '')
        if not _CLARIFY_HINT_RE.search(prev_str):
            continue
        if any(target in prev_str for target in targets):
            return True
        if len(cur_grams & _question_bigrams(prev_str)) >= 3:
            similar_turns += 1
    return similar_turns >= 1


def assess(text, source, recent=()):
    """Conservative structural signals, not a semantic quality verdict.

    A question or an explicit text task can legitimately quote its subject.
    Only short conversational drafts are triaged. Useful continuations that
    share words can be retained by the bounded model review.
    """
    result = dict(issues=[], opening_overlap=0.0)
    if re.search(r'(?:故意|有意).{0,8}(?:呼应|复读|重复)|(?:接|承接).{0,6}(?:这个|我的)梗', str(source or '')):
        return result
    if (not isinstance(text, str) or not 6 <= len(text) <= 180
            or preserve_requested_text(source) or _text_task(source)):
        return result
    incoming, reply = _fold(str(source or '')[-600:]), _fold(text)
    if len(incoming) < 4 or not reply:
        return result
    if _META_AI_LEAK_RE.search(text):
        result['issues'].append('meta_ai_leak')
    question = '?' in text or '？' in text
    lead, punctuation = _lead(text)
    opening = _fold(lead)
    if not question and 4 <= len(opening) <= 30:
        matcher = SequenceMatcher(None, incoming, opening, autojunk=False)
        blocks = matcher.get_matching_blocks()
        matched = sum(block.size for block in blocks)
        coverage = matched / len(opening)
        result['opening_overlap'] = round(coverage, 3)
        if matched >= 4 and coverage >= .75 and max(b.size for b in blocks) >= 4:
            result['issues'].append('echo_opening')
    if len(reply) >= 6 and reply in incoming:
        result['issues'].append('echo_only')
    reused = False
    for previous in list(recent or ())[-5:]:
        prior = _fold(previous)
        if len(prior) >= 10 and SequenceMatcher(None, prior, reply, autojunk=False).ratio() >= .9:
            result['issues'].append('reused_reply')
            reused = True
            break
    if not reused and _has_repeated_clarify(text, recent):
        result['issues'].append('repeated_clarify')
    if (not question and not result['issues'] and len(text) <= 80
            and re.search(r'确实|的确|也是|还好|还行|挺好|挺不错|也不错|划算|合理|正常|可以理解|没问题|没毛病|就好|反正|总之|至少', text)
            and not re.search(
                r'我(?:倒|才|更|偏|想|要|准备|有点|真|笑|哭|服|裂|酸|慌|怕|懒|馋|累|困|饿|穷|麻|无语|先|已经|刚|来|去|帮|试|选|站)'
                r'|喜欢|讨厌|不同意|反对|支持|不知道|吐槽|犯傻|哈哈|笑死|离谱|救命|卧槽|什么鬼|不会吧|真的假的|为啥|居然|竟然'
                r'|哎|唉|呜|啊啊|麻了|绝了|服了|绷不住|破防|心梗|血压|头疼|兴奋|开心|难过|生气|无语|嫌弃|惊了|震惊|好奇'
                r'|(?:今天|昨天|刚才|现在|最近).{0,8}(?:累|困|饿|忙|开心|难过|生气|无语|慌|怕|不错|挺好|还行|顺利)', text)):
        result['issues'].append('bland_agreement')
    result['issues'] = list(dict.fromkeys(result['issues']))
    return result
