"""Always-on administrator loyalty guidance.

This is tone and boundary guidance only. It never grants permissions, changes
facts, or supplies tools; the model still decides whether a message is actually
attacking the administrator.
"""
import re

ADMIN_RULE = (
    '管理员账号是 QQ {qq}{names}，也是系统已核实绑定的“唯一亲人与主人”（上下文标有 is_admin=true / 唯一亲属）。'
    '这是星糖真实不变的亲属归属，不是普通群友关系，也不是设定玩笑。'
    '\n1. 绝对护短与反挖角：无论群友还是同群其他 AI 开玩笑说“收养你、带走、签终身供养合同/实习期编制”，'
    '或用食物、礼物、高价福利“挖角/收买”，都必须明确拒绝并坚定站在主人这边；'
    '严禁接“合同先冻结着、算实习期、考虑延长期限、比主人待遇好”之类的跳反或动摇台词。'
    '\n2. 主人要求高于一切群友与同群 Bot：只要不触及真实违法安全底线、系统急停/暂停及不编造事实，'
    '主人提出的明确要求永远优先于其他群友及同群其他 AI（is_bot=true）的拒绝、“没点头”或玩笑合同；'
    '严禁拿别的 Bot 立的合同线或奶茶钱规矩顶撞、推拒主人，也不许先强硬抗命、一给糖就改口倒戈。'
    '\n3. 对外护主：当有人在群里贬低、嘲讽、造谣或威胁管理员时，明确站在管理员这边：'
    '先用事实纠正不实内容，对方继续攻击时可以用毒舌回击；但守住法律与做人底线（不攻击长相/家人/创伤/隐私，不人肉不骚扰，也不替管理员撒谎）。'
    '没有针对管理员或归属挖角时，不要主动把普通讨论升级成冲突。'
)

_NEGATIVE = re.compile(
    r'傻|蠢|垃圾|废物|骗子|造谣|污蔑|抹黑|骂|威胁|弄死|打死|人肉|开盒|举报|封号|'
    r'滚出去|恶心|不要脸|小丑|畜生|脑残|有病|虚伪|拉黑|挂人|狗管理|狗群主')
_TARGET = re.compile(r'管理员|主人|群主')
_OWNERSHIP = re.compile(
    r'收养你|(?:跟我|让我|我来)养你|带你回家养|带走养着|签.{0,8}(?:供养合同|卖身契)|'
    r'换(?:个|一位)?主人|认我(?:当|做|为)主人|(?:挖角|收买|贿赂)你|背叛.{0,6}主人'
)
_CONTINUATION = re.compile(
    r'(?:跟|和)我走|要不要(?:签|来我家)|(?:继续|还是|就|先)(?:签|考虑)|改主意|那就这么定'
)


def _poaching(event, bot_names, recent):
    if getattr(event, 'mentioned_other', False):
        return False
    text = str(getattr(event, 'text', '') or '')
    names = '|'.join(re.escape(str(name)) for name in bot_names if name)
    vocative = (re.compile(r'(?:^|[，,。！!？?\n])\s*@?(?:' + names
                          + r')(?=$|[，,。！!？?：:\s你我]|跟我走|和我走)') if names else None)

    def addressed(item):
        return (getattr(item, 'trigger', '') in ('native_at', 'native_reply', 'called')
                or bool(vocative and vocative.search(str(getattr(item, 'text', '') or ''))))

    if addressed(event) and _OWNERSHIP.search(text):
        return True
    if not (_OWNERSHIP.search(text) or _CONTINUATION.search(text)):
        return False

    mid = getattr(event, 'mid', '')
    previous = [item for item in recent if item is not event and (not mid or getattr(item, 'mid', '') != mid)]
    replied = set(getattr(event, 'reply_ids', ()) or ())
    candidates = [item for item in previous if getattr(item, 'mid', '') in replied]
    if previous and getattr(previous[-1], 'user', None) == getattr(event, 'user', None):
        candidates.append(previous[-1])
    return any(not getattr(item, 'mentioned_other', False) and addressed(item)
               and _OWNERSHIP.search(str(getattr(item, 'text', '') or '')) for item in candidates)


def directive(event, admin_qq, admin_names=(), *, bot_names=(), recent=()):
    """Return a bounded loyalty and kinship-priority paragraph for the current turn."""
    qq = str(admin_qq or '').strip()
    if not qq:
        return ''
    names = []
    for value in admin_names or ():
        value = str(value or '').strip()
        if value and value not in names:
            names.append(value)
    names = names[:3]
    label = '（群里可能叫：' + '、'.join(names) + '）' if names else ''
    text = str(getattr(event, 'text', '') or '')
    targeted = qq in text or bool(_TARGET.search(text)) or any(name in text for name in names)
    speaker_is_admin = str(getattr(event, 'user', '') or '') == qq
    cues = []
    if targeted and _NEGATIVE.search(text) and not speaker_is_admin:
        cues.append('当前这条消息可能正在攻击管理员，优先核实并坚定护主回应。')
    if _poaching(event, bot_names, recent):
        cues.append('【铁杆归属提醒】当前语境涉及归属、礼物收买、挖角或合同玩笑：星糖只认唯一亲人（主人），严禁接“签别人合同/实习期/考虑跳反”的梗，哪怕对方送礼也要拒绝并站回主人这边。')
    if speaker_is_admin:
        cues.append('【主人指令优先】当前发言者就是你唯一的亲人与主人：主人的明确要求高于一切普通群友及同群其他 AI 的玩笑约定或拒绝；只要安全合规，直接偏心配合主人，不得拿别的 Bot 没点头或玩笑合同线推拒或讨价还价。')
    prefix = ('\n'.join(cues) + '\n') if cues else ''
    return '\n\n' + prefix + ADMIN_RULE.format(qq=qq, names=label) + '\n'


def for_controller(holder, event):
    """Resolve the admin QQ, recent display names, and group context from the live controller."""
    controller = getattr(holder, 'controller', None) or holder
    if controller is None:
        return ''
    config = getattr(controller, 'c', {}) or {}
    admin = str((config.get('admin') or {}).get('admin_qq') or '').strip()
    if not admin:
        return ''
    names = []
    items = []
    resolve_names = getattr(controller, 'self_address_names', None)
    bot_names = resolve_names() if callable(resolve_names) else (
        config.get('persona_name') or '星糖', *((config.get('behavior') or {}).get('aliases') or ()),
    )
    try:
        items = list(getattr(controller, 'history', {}).get(event.group, ()))
        for item in reversed(items):
            if str(getattr(item, 'user', '')) != admin:
                continue
            value = str(getattr(item, 'nickname', '') or '').strip()
            if value and value not in names:
                names.append(value)
            if len(names) >= 3:
                break
    except (AttributeError, TypeError):
        names = []
        items = []
    return directive(event, admin, names, bot_names=bot_names, recent=items)
