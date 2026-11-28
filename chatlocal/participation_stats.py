"""Beginner-facing, read-only participation and relationship statistics."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .closure import confirmed_segments
from .daily_logs import page

REASON_LABELS = {
    'explicit': '直接叫她、任务或动作请求',
    'private': '私聊',
    'interest': '话题是她感兴趣的',
    'question': '有人在问问题',
    'serious': '话题比较认真或需要帮助',
    'short': '消息太短或只是应答',
    'busy_group': '群里同时说话的人多',
    'same_user_recent': '同一个人刚说过话',
    'bot_spoke_recently': '她刚说过话，先让别人接',
    'follow_own_reply': '在接自己上一句',
    'relationship': '和这位群友的关系影响了判断',
    'self_rest': '她正在休息',
}
ACTION_LABELS = {
    'react': '接话',
    'reply_later': '稍后接话',
    'observe': '先观察',
    'ignore': '不接话',
}
DELIVERY_FIELDS = ('confirmed_turns', 'merged_confirmed', 'partial_turns', 'merged_partial',
                   'unknown_turns', 'unresolved_merges')


def _day(ts):
    return datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d')


def view(closure, relationship, account, persona, group, *, days=7, now=None,
         max_records=3000):
    days = max(1, min(30, int(days)))
    now = float(closure.clock() if now is None else now)
    since = max(0.0, now - days * 86400)
    source = 'group:' + str(group)
    rows, cursor, truncated = [], '', False
    for _ in range(20):
        data = page(closure, dict(source=source, since=since, until=now,
                                  limit=200, cursor=cursor), account=account)
        rows.extend(data.get('items') or [])
        cursor = data.get('next_cursor') or ''
        if not cursor:
            break
        if len(rows) >= max_records:
            truncated = True
            break
    rows = rows[:max_records]
    actions = Counter()
    scores = []
    reasons = Counter()
    truncated = truncated or bool(cursor)
    daily = defaultdict(Counter)
    legacy = 0
    for row in rows:
        data = row.get('data') or {}
        if data.get('trigger') not in (None, '', 'ordinary_batch', 'ordinary'):
            continue
        attention = data.get('attention')
        if not isinstance(attention, dict):
            legacy += 1
            continue
        action = str(attention.get('action') or '')
        if action not in ACTION_LABELS:
            continue
        actions[action] += 1
        try:
            score = float(attention.get('score'))
            if 0 <= score <= 1:
                scores.append(score)
        except (TypeError, ValueError):
            pass
        for reason in attention.get('reasons') or []:
            if reason:
                reasons[str(reason)] += 1
        day = _day(row.get('at') or now)
        bucket = daily[day]
        if action in ('react', 'reply_later'):
            bucket['spoke'] += 1
        else:
            bucket['silent'] += 1
        if row.get('linked_state'):
            if row['linked_state'] == 'unavailable':
                bucket['unresolved_merges'] += 1
            elif confirmed_segments(row.get('linked_segments')):
                if row['linked_state'] == 'sent':
                    bucket['merged_confirmed'] += 1
                elif row['linked_state'] in ('partial', 'unknown'):
                    bucket['merged_partial'] += 1
        else:
            state = row.get('state')
            has_receipt = bool(confirmed_segments(data.get('segments')))
            if state == 'unknown' or (state in ('sent', 'partial') and not has_receipt):
                bucket['unknown_turns'] += 1
            if state in ('sent', 'partial', 'unknown') and has_receipt:
                bucket['confirmed_turns'] += 1
                if state != 'sent':
                    bucket['partial_turns'] += 1
    considered = actions['react'] + actions['reply_later'] + actions['observe'] + actions['ignore']
    spoke = actions['react'] + actions['reply_later']
    silent = actions['observe'] + actions['ignore']
    start_day = datetime.fromtimestamp(since).date()
    end_day = datetime.fromtimestamp(now).date()
    trend = []
    day = start_day
    while day <= end_day:
        key = day.strftime('%Y-%m-%d')
        bucket = daily[key]
        trend.append(dict(date=key, spoke=bucket['spoke'], silent=bucket['silent'],
                          **{field: bucket[field] for field in DELIVERY_FIELDS}))
        day += timedelta(days=1)
    outcomes = {field: sum(bucket[field] for bucket in daily.values()) for field in DELIVERY_FIELDS}
    top_reasons = [dict(reason=key, label=REASON_LABELS.get(key, key), count=count)
                   for key, count in reasons.most_common(6)]
    relationship_summary = relationship.summary(account, persona, group, limit=6) if relationship else dict(
        total=0, familiar=0, trusted=0, tense=0, top=[])
    return dict(
        group=str(group), days=days,
        period=dict(since=since, until=now),
        summary=dict(messages=len(rows), considered=considered, spoke=spoke, silent=silent,
                     legacy=legacy, speak_rate=(round(spoke / considered * 100, 1) if considered else 0),
                     confirmed_rate=(round(outcomes['confirmed_turns'] / considered * 100, 1) if considered else None),
                     average_score=(round(sum(scores) / len(scores) * 100) if scores else 0),
                     actions={ACTION_LABELS[key]: actions[key] for key in ('react', 'reply_later', 'observe', 'ignore')},
                     **outcomes),
        reasons=top_reasons,
        trend=trend,
        relationships=relationship_summary,
        truncated=truncated,
        note='只统计有注意力判断的普通群消息。已发轮次按自己的发送回执计，合并原消息单列。'
    )
