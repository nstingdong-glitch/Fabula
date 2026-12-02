"""Stage 4 structured world_context v2 and world_status(topic) formatter."""
from datetime import datetime

from .manifest import (
    ALL_ITEMS, DEFAULT_OUTFIT_ACCESSORY, DEFAULT_OUTFIT_COLOR,
    OUTFIT_ACCESSORIES, OUTFIT_COLORS, POSE_LABELS, TZ_SHANGHAI,
    WORLD_ITEMS, ZONES, describe_outfit_brief, normalize_outfit, normalize_zone_id,
)
from ..life_schedule import safe_text


def describe_world_context_v2(snapshot: dict, *, autonomy_state: dict | None = None,
                              weather: dict | None = None, unread_notes: int = 0,
                              latest_note: str = '', max_len: int = 140) -> str:
    """Build structured world_context v2:
    正在{activity}（{n}分钟，{进度}）·刚才{last_event}·接下来想{next_plan}·{需求提示}
    """
    if not snapshot:
        return ''
    ch = snapshot.get('character') or {}
    stats = snapshot.get('stats') or {}
    act = snapshot.get('current_activity') or {}
    now = float(snapshot.get('server_time') or 0.0)
    zone_id = normalize_zone_id(ch.get('zone_id') or '')
    zone = ZONES.get(zone_id) or {}
    zone_name = zone.get('name') or '小屋一层'
    anchor = (zone.get('anchors') or {}).get(ch.get('anchor_id') or '') or {}
    pose = POSE_LABELS.get(ch.get('pose') or 'idle_down', '待着')

    if act and act.get('label'):
        started = float(act.get('started_at') or now)
        ends = float(act.get('ends_at') or now)
        elapsed_min = max(1, int((now - started) / 60.0)) if now > started else 0
        total = max(1.0, ends - started)
        pct = min(100, max(0, int(round(((now - started) / total) * 100)))) if ends > started else 0
        if elapsed_min > 0:
            doing = f'正在{act["label"]}（{elapsed_min}分钟，{pct}%）'
        else:
            doing = f'正在{act["label"]}'
    else:
        loc = f'{zone_name}的{anchor["label"]}' if anchor.get('label') else zone_name
        doing = f'正在{loc}{pose}'

    parts = [doing]

    outfit_c, outfit_a = normalize_outfit(ch.get('outfit_color'), ch.get('outfit_accessory'))
    if outfit_c != DEFAULT_OUTFIT_COLOR or outfit_a != DEFAULT_OUTFIT_ACCESSORY:
        outfit_brief = describe_outfit_brief(outfit_c, outfit_a)
        if outfit_brief:
            parts.append(f'今日穿搭：{outfit_brief}')

    logs = snapshot.get('recent_logs') or []
    if logs:
        last_summary = safe_text((logs[0] or {}).get('summary') or '', 24)
        if last_summary:
            parts.append(f'刚才{last_summary}')

    plan_hint = ''
    if autonomy_state and autonomy_state.get('daily_intention'):
        plan_hint = safe_text(autonomy_state['daily_intention'], 22)
    else:
        plan = snapshot.get('daily_plan') or {}
        if plan.get('current_block_label'):
            plan_hint = safe_text(plan['current_block_label'], 22)
    if plan_hint:
        parts.append(f'接下来想{plan_hint}')

    craving_id = str((autonomy_state or {}).get('craving_item') or '')
    satiety = float(stats.get('satiety', 80))
    hydration = float(stats.get('hydration', 80))
    energy = float(stats.get('energy_score', 80))
    if craving_id in WORLD_ITEMS:
        parts.append(f'想吃{WORLD_ITEMS[craving_id]["name"]}')
    elif satiety < 35 or hydration < 35:
        parts.append('有点饿和口渴')
    elif energy < 30:
        parts.append('有点困想歇会儿')

    kitchen = snapshot.get('kitchen') or {}
    if kitchen.get('ready_to_collect'):
        parts.append(f'烤箱{kitchen.get("oven_queue", {}).get("recipe_name", "点心")}烤好啦')
    farm = snapshot.get('farm') or {}
    if int(farm.get('mature_count', 0)) > 0:
        parts.append(f'菜地有{farm["mature_count"]}株熟了')
    if int(farm.get('orchard_mature_count', 0)) > 0:
        parts.append(f'果园有{farm["orchard_mature_count"]}棵果树熟了')

    if weather:
        wstr = ''
        try:
            from ..world_weather import WorldWeather
            wstr = WorldWeather.describe_brief(weather)
        except Exception:
            wstr = ''
        if not wstr and weather.get('condition_label'):
            temp = weather.get('temperature_c')
            wstr = f'窗外{weather["condition_label"]}' + (f'{temp}℃' if temp is not None else '')
        if wstr:
            parts.append(wstr)

    if unread_notes and latest_note:
        parts.append(f'未读纸条：{safe_text(latest_note, 18)}')

    text = '小房间近况：' + '·'.join(parts)
    if len(text) <= max_len:
        return text
    return text[:max_len - 1] + '…'


def format_status_topic(world_obj, account: str, persona: str, topic: str, now: float) -> dict:
    """Structured answer for chat tool world_status(topic)."""
    topic = str(topic or 'bag').strip().lower()
    snap = world_obj.snapshot(account, persona, now=now)
    if topic == 'bag':
        inv = snap.get('inventory') or {}
        items = [
            {'item_id': iid, 'name': ALL_ITEMS.get(iid, {}).get('name', iid), 'count': int(cnt)}
            for iid, cnt in inv.items() if int(cnt) > 0
        ]
        summary = '、'.join(f'{x["name"]}×{x["count"]}' for x in items[:15]) or '背包现在空空的'
        wallet = snap.get('wallet') or {}
        return {'topic': 'bag', 'star_coins': wallet.get('star_coins', 0),
                'items': items, 'summary': f'星币 {wallet.get("star_coins", 0)}；背包：{summary}'}
    if topic == 'farm':
        farm = snap.get('farm') or {}
        plots = farm.get('plots') or {}
        orchard_slots = farm.get('orchard_slots') or {}
        desc = []
        for k, p in list(plots.items())[:12]:
            status = '已成熟' if p.get('stage_index', 0) >= 3 else ('已浇水' if p.get('watered_until_unix', 0) > now else '需要浇水')
            desc.append(f'{k}({p.get("crop_id")}:{status})')
        stage_cn = {0: '树苗期', 1: '成长期', 2: '开花期', 3: '青果期', 4: '已成熟'}
        orchard_desc = []
        empty_slots = 0
        for sid, t in orchard_slots.items():
            if isinstance(t, dict) and t.get('crop_id'):
                orchard_desc.append(f'{t.get("name", sid)}({stage_cn.get(int(t.get("stage_index", 0)), "生长中")})')
            else:
                empty_slots += 1
        if orchard_desc:
            orchard_text = '；果园：' + '、'.join(orchard_desc) + (f'（空树坑 {empty_slots} 个）' if empty_slots else '')
        elif orchard_slots:
            orchard_text = f'；果园：{len(orchard_slots)} 个空树坑待种树苗'
        else:
            orchard_text = ''
        return {'topic': 'farm', 'farm': farm,
                'summary': f'菜地共种 {len(plots)} 格，成熟 {farm.get("mature_count", 0)} 株，干土 {farm.get("dry_count", 0)} 格{orchard_text}。' + (' '.join(desc) if desc else '')}
    if topic == 'kitchen':
        k = snap.get('kitchen') or {}
        if k.get('ready_to_collect'):
            st = f'烤箱里的{k["oven_queue"]["recipe_name"]}已经烤好待领取'
        elif k.get('occupied'):
            mins = max(1, int(k.get('remaining_sec', 0) / 60))
            st = f'正在烤{k["oven_queue"]["recipe_name"]}（还剩约 {mins} 分钟）'
        else:
            st = '烤箱空闲中'
        table = f'；桌上摆着{k["table_dish_name"]}' if k.get('table_dish_name') else ''
        return {'topic': 'kitchen', 'kitchen': k, 'summary': st + table}
    if topic == 'diary':
        logs = snap.get('recent_logs') or []
        lines = [f'{datetime.fromtimestamp(float(l["at"]), TZ_SHANGHAI).strftime("%H:%M")} {l["summary"]}'
                 for l in logs[:8]]
        return {'topic': 'diary', 'entries': logs[:8], 'summary': '；'.join(lines) or '今天还没记下新的小日记'}
    if topic == 'plan':
        plan = snap.get('daily_plan') or {}
        blocks = plan.get('blocks') or []
        lines = [f'{b["hours"][0]:02d}-{b["hours"][1]:02d}点:{b["label"]}' for b in blocks]
        return {'topic': 'plan', 'plan': plan, 'summary': '；'.join(lines)}
    if topic == 'town':
        shops = snap.get('shops') or []
        npcs = snap.get('npcs') or []
        open_shops = [s['name'] for s in shops if s.get('is_open')]
        present_npcs = [f'{n["name"]}({ZONES.get(n["zone_id"], {}).get("name", n["zone_id"])})'
                        for n in npcs if n.get('present')]
        return {'topic': 'town', 'shops': shops, 'npcs': npcs,
                'summary': f'营业中：{"、".join(open_shops) or "暂无"}；小镇伙伴：{"、".join(present_npcs) or "都在休息"}'}
    if topic == 'social':
        social = snap.get('social') or []
        quota = snap.get('gift_quota') or {}
        lines = [f'{s["display_name"]}(送过{s["gift_count"]}次,上次:{s["last_gift_label"]})' for s in social[:6]]
        return {'topic': 'social', 'social': social, 'gift_quota': quota,
                'summary': f'今日礼物额度已用 {quota.get("used", 0)}/{quota.get("limit", 10)}；' + ('；'.join(lines) or '今天还没收到群友投喂')}
    if topic == 'outfit':
        ch = snap.get('character') or {}
        outfit_c, outfit_a = normalize_outfit(ch.get('outfit_color'), ch.get('outfit_accessory'))
        summary = describe_outfit_brief(outfit_c, outfit_a)
        return {
            'topic': 'outfit',
            'outfit_color': outfit_c,
            'outfit_accessory': outfit_a,
            'color_name': str((OUTFIT_COLORS.get(outfit_c) or {}).get('name') or outfit_c),
            'accessory_name': str((OUTFIT_ACCESSORIES.get(outfit_a) or {}).get('name') or outfit_a),
            'summary': f'今天穿着{summary}。',
        }
    if topic == 'mailbox':
        mb = snap.get('mailbox') or {}
        if mb.get('has_mail'):
            summary = f'庭院小信箱小红旗翘起啦：有来自{mb.get("sender_name", "邻居")}的「{mb.get("title", "新纸条")}」（附赠 {mb.get("reward_label", "小礼物")}）待查收。'
        else:
            summary = f'今天已查收{mb.get("sender_name", "邻居")}的信箱纸条「{mb.get("title", "")}」（{mb.get("reward_label", "")}），明天会刷新新信件。'
        return {'topic': 'mailbox', 'mailbox': mb, 'summary': summary}
    return {'topic': topic, 'summary': '可查询 topic：bag / farm / kitchen / diary / plan / town / social / outfit / mailbox'}
