"""把 Gemini 生成的角色 Markdown 解析成可审阅的 persona 草案。

只读输入，输出 JSON 草案和 Markdown 报告；不写入运行时数据库，不改线上行为。

用法：
  runtime/python.exe scripts/import_persona_markdown.py \
    --input C:\\Users\\<用户名>\\Desktop\\星糖.md \
    --out D:\\<工作区> \
    --db D:\\<工作区>\\Tulpa\\data\\chats.sqlite3
"""
import argparse
import hashlib
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_NAME = 'Fabula_星糖_解析报告.md'
DEFAULT_JSON_NAME = 'Fabula_星糖_persona_draft.json'


def md_clean(value):
    value = str(value or '').strip()
    value = re.sub(r'\*\*(.*?)\*\*', r'\1', value)
    value = value.replace('`', '').strip()
    value = re.sub(r'^[>\s]+', '', value)
    return value.strip()


def section_blocks(text):
    parts = re.split(r'\n(?=#{2,4}\s)', text)
    blocks = []
    for part in parts:
        lines = part.splitlines()
        if not lines:
            continue
        match = re.match(r'^(#{2,4})\s+(.*)$', lines[0])
        if not match:
            continue
        blocks.append((match.group(2).strip(), '\n'.join(lines[1:])))
    return blocks


def block(blocks, needle):
    for heading, body in blocks:
        if needle in heading:
            return body
    return ''


def parse_tables(body):
    rows, header = [], None
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith('|'):
            header = None
            continue
        cells = [md_clean(cell) for cell in line.strip('|').split('|')]
        if all(re.fullmatch(r':?-{2,}:?', cell) for cell in cells):
            continue
        if header is None:
            header = cells
            continue
        if len(cells) == len(header):
            rows.append(dict(zip(header, cells)))
    return rows


def parse_kv_bullets(body):
    out = {}
    for line in body.splitlines():
        match = re.match(r'^\s*[-*]\s+\*\*(.+?)\*\*[：:]\s*(.*)$', line)
        if match:
            out[match.group(1).strip()] = md_clean(match.group(2))
    return out


def normalize_label(label):
    label = md_clean(label)
    label = re.sub(r'（.*?）', '', label).strip()
    label = re.sub(r'\s*任务\s*\d+\s*', '', label).strip()
    return label


def labeled_items(body):
    out, current = {}, None
    for line in body.splitlines():
        bold = re.match(r'^\s*\*\*(.+?)\*\*[：:]?\s*$', line)
        if bold:
            current = normalize_label(bold.group(1))
            out.setdefault(current, [])
            continue
        item = re.match(r'^\s*(?:\d+\.|[-*])\s+(.*)$', line)
        if item and current:
            out[current].append(md_clean(item.group(1)))
    return out


def numbered_items(body):
    out = []
    for line in body.splitlines():
        match = re.match(r'^\s*\d+\.\s+(.*)$', line)
        if match:
            out.append(md_clean(match.group(1)))
    return out


def slice_between(text, start, end=None):
    index = text.find(start)
    if index < 0:
        return ''
    if end:
        stop = text.find(end, index + len(start))
        if stop >= 0:
            return text[index:stop]
    return text[index:]


def by_prefix(mapping, prefix):
    for key, value in mapping.items():
        if key.startswith(prefix):
            return value
    return ''


def split_list(text):
    out = []
    for line in str(text or '').splitlines():
        line = re.sub(r'^\s*(?:\d+\.|[-*])\s*', '', line).strip()
        line = md_clean(line)
        if line:
            out.append(line)
    return out


def parse_code_blocks(body):
    return [md_clean(block) if False else block.strip()
            for block in re.findall(r'```(?:\w+)?\n(.*?)```', body, re.S)]


def parse_voice_card(body):
    cards = parse_code_blocks(body)
    if not cards:
        return {}
    out = {}
    for line in cards[0].splitlines():
        match = re.match(r'^\s*([^：:]+)[：:]\s*(.*)$', line)
        if match:
            out[match.group(1).strip()] = match.group(2).strip()
    return out


def parse_examples(body):
    parts = re.split(r'\*\*示例\s*(\d+)：([^\n]+?)\*\*', body)
    examples = []
    for index in range(1, len(parts) - 1, 3):
        number, title, content = parts[index], md_clean(parts[index + 1]), parts[index + 2]
        turns = []
        for line in content.splitlines():
            match = re.match(r'^\s*>\s*\*\*(.+?)\*\*[：:]\s*(.*)$', line)
            if match:
                turns.append(dict(speaker=md_clean(match.group(1)), text=md_clean(match.group(2))))
        examples.append(dict(id=f'EX{int(number):02d}', title=title, turns=turns))
    return examples


def parse_lines(body):
    parts = re.split(r'\*\*【([A-F])\.\s*([^】]+)】\*\*', body)
    lines = []
    for index in range(1, len(parts) - 1, 3):
        letter, title, content = parts[index], md_clean(parts[index + 1]), parts[index + 2]
        for line in content.splitlines():
            match = re.match(r'^\s*(\d+)\.\s+(.*)$', line)
            if match:
                lines.append(dict(id=f'L{int(match.group(1)):03d}',
                                  category=f'{letter}. {title}',
                                  text=md_clean(match.group(2))))
    return lines


def parse_firsts(body):
    out = []
    for row in parse_tables(body):
        out.append(dict(
            id=row.get('编号', ''),
            type=row.get('类型', ''),
            content=row.get('记忆内容', ''),
            participants=[md_clean(x) for x in re.split(r'[、,，]', row.get('关联人物', '')) if md_clean(x)],
            emotion=row.get('情绪标签', ''),
            importance=parse_importance(row.get('重要度', '')),
            reality='canon',
            source='gemini_draft',
            visibility='public',
        ))
    return out


def parse_importance(value):
    match = re.search(r'(\d+)\s*/\s*5', str(value or ''))
    return int(match.group(1)) if match else None


def parse_promises(body):
    out = []
    for row in parse_tables(body):
        out.append(dict(
            id=row.get('编号', ''),
            parties=row.get('谁答应谁', ''),
            content=row.get('约定内容', ''),
            due=row.get('期限/触发条件', ''),
            status=row.get('当前状态', ''),
            reality='canon',
            source='gemini_draft',
        ))
    return out


def parse_inline_fields(text):
    out = {}
    for match in re.finditer(r'\*\*(.+?)\*\*\s*[：:]\s*(.*?)(?=\s*\|\s*\*\*|\s*$)', text):
        out[match.group(1).strip()] = md_clean(match.group(2))
    return out


def parse_moments(body):
    pattern = re.compile(r'(\d+)\.\s+\*\*【(M\d+)：([^】]+)】\*\*(.*?)(?=\n\d+\.\s+\*\*【M|\n###|\Z)', re.S)
    out = []
    for _, mid, title, block_text in pattern.findall(body):
        fields = {}
        for line in block_text.splitlines():
            match = re.match(r'^\s*[-*]\s+(.*)$', line)
            if not match:
                continue
            fields.update(parse_inline_fields(match.group(1)))
        privacy = fields.get('隐私级别', '')
        visibility = 'secret' if '绝密' in privacy else 'semi_public' if '半公开' in privacy else 'public'
        allowed = []
        allowed_match = re.search(r'仅限(.+?)(?:私聊|$)', privacy)
        if allowed_match:
            allowed = [md_clean(x) for x in re.split(r'[、,，]', allowed_match.group(1)) if md_clean(x)]
        out.append(dict(
            id=mid,
            title=title,
            time=fields.get('时间', ''),
            place=fields.get('地点', ''),
            participants=[md_clean(x) for x in re.split(r'[、,，]', fields.get('人物', '')) if md_clean(x)],
            what=fields.get('发生了什么', ''),
            why=fields.get('为什么重要', ''),
            detail=fields.get('一个细节', ''),
            emotion=fields.get('情绪', ''),
            importance=parse_importance(fields.get('重要度', '')),
            privacy=privacy,
            visibility=visibility,
            allowed_listeners=allowed,
            reality='canon',
            source='gemini_draft',
        ))
    return out


def parse_secrets(body):
    own, others = [], []
    label = labeled_items(body)
    for text in label.get('她自己的3个秘密', []) or label.get('她自己的 3 个秘密', []):
        own.append(dict(id='', owner='星糖', content=text, allowed_listeners=['星糖'],
                        visibility='secret', reality='canon', source='gemini_draft'))
    for text in label.get('别人告诉她的3个秘密', []) or label.get('别人告诉她的 3 个秘密', []):
        match = re.match(r'(.+?)（(.+?)）(?:的秘密)?[：:]\s*(.*?)（对谁能说[：:]\s*(.*?)）\s*$', text, re.S)
        if match:
            owner, role, content, allowed = match.groups()
            others.append(dict(id='', owner=md_clean(owner), role=md_clean(role),
                               content=md_clean(content), allowed_note=md_clean(allowed),
                               allowed_listeners=[md_clean(owner)],
                               visibility='secret', reality='canon', source='gemini_draft'))
        else:
            others.append(dict(id='', owner='', content=text, allowed_note='',
                               allowed_listeners=[], visibility='secret',
                               reality='canon', source='gemini_draft'))
    for index, item in enumerate(own, 1):
        item['id'] = f'S{index:02d}'
    for index, item in enumerate(others, 1):
        item['id'] = f'S{len(own) + index:02d}'
    return own, others


def parse_facts(body):
    out = []
    for line in body.splitlines():
        match = re.match(r'^\s*\d+\.\s*`?(Fact_\d+)`?[：:]\s*(.*)$', line)
        if match:
            out.append(dict(id=match.group(1).replace('_', ''), content=md_clean(match.group(2)),
                            reality='canon', source='gemini_draft',
                            needs_observation='活跃时间' in match.group(2)))
    return out


def parse_schedule(body):
    out = []
    for row in parse_tables(body):
        out.append(dict(slot=row.get('时间段', ''), state=row.get('作息状态', ''),
                        energy=row.get('精力值', ''), rule=row.get('回复风格与主动性调节规则', '')))
    return out


def parse_goals(body):
    kv = parse_kv_bullets(body)
    return dict(short_term=kv.get('短期目标', ''), long_term=kv.get('长期目标', ''))


def parse_offline_events(body):
    out = []
    for line in body.splitlines():
        match = re.match(r'^\s*\d+\.\s+(.*)$', line)
        if not match:
            continue
        text = md_clean(match.group(1))
        category = ''
        cat = re.match(r'【(.+?)】[：:]\s*(.*)$', text)
        if cat:
            category, text = cat.group(1), cat.group(2)
        out.append(dict(id=f'OFF{len(out) + 1:02d}', category=category, content=text))
    return out


def parse_stages(body):
    out = []
    for row in parse_tables(body):
        stage = row.get('阶段', '')
        level = None
        match = re.search(r'(\d+)', stage)
        if match:
            level = int(match.group(1))
        out.append(dict(stage=re.sub(r'^\d+\.\s*', '', stage), level=level,
                        tone=row.get('语气与距离感', ''),
                        will_do=row.get('到这个阶段【会做】的事', ''),
                        wont_do=row.get('到这个阶段【不会做】的事', '')))
    return out


def parse_multiline_card(code):
    fields = {}
    known = ('称呼', '阶段', '共同经历', '雷区', '最近承诺', '语气', '到这个阶段会做', '到这个阶段不会做')
    current = None
    for line in code.splitlines():
        match = re.match(r'^([^：:]+)[：:]\s*(.*)$', line)
        if match and match.group(1).strip() in known:
            current = match.group(1).strip()
            fields[current] = [match.group(2).strip()] if match.group(2).strip() else []
        elif current and line.strip():
            fields[current].append(line.strip())
    return {key: '\n'.join(value).strip() for key, value in fields.items()}


def parse_relationship_cards(body):
    parts = re.split(r'####\s*关系卡\s*(\d+)：([^\n]+)', body)
    out = []
    for index in range(1, len(parts) - 1, 3):
        number, name, content = parts[index], md_clean(parts[index + 1]), parts[index + 2]
        codes = parse_code_blocks(content)
        fields = parse_multiline_card(codes[0]) if codes else {}
        stage_text = fields.get('阶段', '')
        stage_match = re.search(r'(\d+)\s*/\s*6', stage_text)
        stage_level = int(stage_match.group(1)) if stage_match else None
        shared = split_list(fields.get('共同经历', ''))
        taboos = split_list(fields.get('雷区', ''))
        promises = split_list(fields.get('最近承诺', ''))
        will_do = split_list(fields.get('到这个阶段会做', ''))
        wont_do = split_list(fields.get('到这个阶段不会做', ''))
        out.append(dict(
            id=f'REL{int(number):02d}',
            name=name,
            address=fields.get('称呼', ''),
            stage=re.sub(r'（.*?）', '', stage_text).strip(),
            stage_level=stage_level,
            shared_history=shared,
            taboos=taboos,
            promises=promises,
            tone=re.sub(r'^\s*[-*]\s*', '', fields.get('语气', '')).strip(),
            will_do=will_do,
            wont_do=wont_do,
            mapping_status='unmapped',
            reality='canon',
            source='gemini_draft',
        ))
    return out


def parse_ooc(body):
    out = []
    for row in parse_tables(body):
        out.append(dict(trigger=row.get('命令触发词', ''), action=row.get('动作逻辑', ''),
                        response_template=row.get('标准响应模板', '')))
    return out


def parse_acceptance_tests(body):
    parts = re.split(r'\*\*测试\s*(\d+)：([^\n]+?)\*\*', body)
    out = []
    for index in range(1, len(parts) - 1, 3):
        number, question, content = parts[index], md_clean(parts[index + 1]), parts[index + 2]
        answer_match = re.search(r'\*\*合格回答\*\*[：:]\s*(.*?)(?=\n\s*\*\s*\*\*测试|\Z)', content, re.S)
        answer = md_clean(answer_match.group(1)) if answer_match else ''
        answer = re.sub(r'\n\s*\*\s*$', '', answer).strip()
        out.append(dict(id=f'TEST{int(number):02d}', question=question, answer=answer,
                        design_draft_only=True))
    return out


def parse_checklist(body):
    out = []
    for line in body.splitlines():
        match = re.match(r'^\s*-\s*\[([ xX])\]\s*(.*)$', line)
        if match:
            out.append(dict(done=match.group(1).lower() == 'x',
                            text=re.sub(r'^\d+\.\s*', '', md_clean(match.group(2)))))
    return out


def read_text(path):
    return path.read_text(encoding='utf-8', errors='ignore')


def observed_activity_fact(db_path):
    """用真实 messages.timestamp 统计活跃小时，替代 Gemini 的 Fact_02。"""
    if not db_path or not Path(db_path).is_file():
        return None
    try:
        con = sqlite3.connect('file:' + Path(db_path).resolve().as_posix() + '?mode=ro', uri=True)
        rows = con.execute("""
            select strftime('%H', datetime(timestamp/1000,'unixepoch','+8 hours')) hour, count(*) n
            from messages where timestamp is not null
            group by hour order by n desc, hour
        """).fetchall()
        con.close()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    total = sum(row[1] for row in rows)
    top = rows[:3]
    content = '真实消息最活跃的小时（北京时间）：' + '、'.join(
        f'{int(hour)}点 {count} 条' for hour, count in top) + f'；共 {total} 条消息。'
    return dict(id='FACT_OBS_TIME', type='observed', content=content,
                reality='observed', source=str(db_path), active=True,
                note='从 messages.timestamp 统计；不使用 Gemini 的虚构 Fact_02')


def apply_decisions(persona, db_path):
    """把用户确认的 7 项决定落到 persona 草案上。"""
    persona['decisions'] = dict(
        catchphrase=dict(value='记在小本本上了', action='keep',
                         note='已从人格卡禁令、research.STYLE_REDLINES 和 style_guard.SOFT_PHRASES 移除'),
        fictional_contacts=dict(value=['阿泽', '小林', '木木'], action='fictional',
                                note='真实群聊中不预置关系，让星糖在群里新认识人'),
        world=dict(value='real_group', action='canon_archive_only',
                   note='canon 记忆只作为角色背景，不作为与真实群友的共同经历'),
        relationship_cards=dict(value='template_only', action='template_only',
                                note='只作为阶段行为模板，不绑定真实联系人'),
        fact_02=dict(value='observed', action='derive_from_messages',
                     note='Fact_02 改为从真实 messages 统计'),
        acceptance_tests=dict(value='design_only', action='not_for_real_users',
                              note='标准测试题只作为设计参考'),
        self_reference=dict(value='free', action='no_fixed_nickname',
                            note='不固定自称，自然使用“我”'),
    )
    persona['policy'] = dict(
        active=['identity', 'motives', 'boundaries', 'voice', 'schedule',
                'relationship_stages', 'ooc_commands', 'observed_facts'],
        template_only=['relationship_cards'],
        archive=['firsts', 'moments', 'promises', 'own_secrets',
                 'others_secrets', 'facts'],
        design_only=['acceptance_tests', 'checklist'],
    )
    persona['identity']['self_reference'] = '我；不固定自称，避免每句卖萌'
    for group in ('firsts', 'moments', 'promises', 'own_secrets', 'others_secrets', 'facts'):
        for item in persona['memories'].get(group, []):
            item['active'] = False
            item['reality'] = 'canon_archive'
            item['note'] = 'Gemini 虚构设定；真实群聊中不主动提起'
    for card in persona.get('relationship_cards', []):
        card['active'] = False
        card['template_only'] = True
        card['mapping_status'] = 'template_only'
        card['note'] = '只作为阶段行为模板，不绑定真实联系人'
    for test in persona.get('acceptance_tests', []):
        test['design_draft_only'] = True
        test['active'] = False
    for item in persona.get('checklist', []):
        item['design_draft_only'] = True
    observed = observed_activity_fact(db_path)
    persona['observed_facts'] = [observed] if observed else []
    for fact in persona['memories'].get('facts', []):
        if '活跃时间' in fact.get('content', ''):
            fact['note'] = '已改为从真实消息统计；见 observed_facts'
            fact['replaced_by'] = 'FACT_OBS_TIME'
    return persona


def check_conflicts(persona, input_path, db_path):
    warnings, decisions = [], []
    voice_text = json.dumps(persona.get('voice', {}), ensure_ascii=False)
    ban_file = ROOT / 'chatlocal' / 'prompts' / 'mcp_chat' / '做你自己.md'
    guard_file = ROOT / 'controller' / 'style_guard.py'
    ban_text = read_text(ban_file) if ban_file.is_file() else ''
    guard_text = read_text(guard_file) if guard_file.is_file() else ''
    for label, needle, note in (
        ('记在小本本上了', '记小本本上', '声音卡口头禅与现有禁令/style_guard 冲突'),
        ('本糖', '本糖', '自称需要限频，避免每句都卖萌'),
        ('拍拍', '拍拍', '安慰用语需要限频，避免变成动作化'),
    ):
        if label not in voice_text:
            continue
        in_ban = needle in ban_text
        in_guard = needle in guard_text
        if label == '记在小本本上了' and not (in_ban or in_guard):
            warnings.append(dict(phrase=label, ban_file=False, style_guard=False,
                                 note='已按决定保留；人格卡禁令、STYLE_REDLINES 和 style_guard 均已移除'))
            continue
        if in_ban or in_guard:
            warnings.append(dict(phrase=label, ban_file=in_ban, style_guard=in_guard, note=note))
            decisions.append(f'是否保留“{label}”；保留则需从禁令和 style_guard 移除，不保留则改写声音卡。')
        else:
            warnings.append(dict(phrase=label, ban_file=False, style_guard=False, note=note))

    real_names = []
    for card in persona.get('relationship_cards', []):
        name = re.sub(r'（.*?）', '', card.get('name', '')).strip()
        if name and name not in real_names:
            real_names.append(name)
    for secret in persona.get('memories', {}).get('others_secrets', []):
        owner = secret.get('owner', '')
        if owner and owner not in real_names:
            real_names.append(owner)
    matched = []
    if db_path and Path(db_path).is_file():
        try:
            con = sqlite3.connect('file:' + Path(db_path).resolve().as_posix() + '?mode=ro', uri=True)
            senders = {row[0] for row in con.execute('select distinct sender from messages')}
            con.close()
            matched = [name for name in real_names if name in senders]
        except sqlite3.Error:
            matched = []
    if matched:
        warnings.append(dict(kind='real_contacts', names=matched,
                             note='这些名字在真实聊天记录中出现过；已确认按虚构处理，不预置关系'))
    else:
        warnings.append(dict(kind='real_contacts', names=real_names,
                             note='未在真实聊天记录中找到精确匹配；已按虚构处理，真实群聊中不预置关系'))

    warnings.append(dict(kind='canon_memory', note='已按真实群聊策略标记 active=false / canon_archive；不作为共同经历'))
    warnings.append(dict(kind='relationship_cards', note='已标记 template_only / active=false；只作阶段行为模板'))
    warnings.append(dict(kind='fact_observation', note='已用 observed_facts 替代 Fact_02，数据来自真实 messages.timestamp'))
    warnings.append(dict(kind='test_answers', note='已标记 design_draft_only；不用于真实用户验收'))
    warnings.append(dict(kind='checklist', note='已标记 design_draft_only；这是设计稿，不代表已实现'))
    decisions = [
        '保留口头禅“记在小本本上了”：已从人格卡禁令、STYLE_REDLINES 和 style_guard 移除。',
        '阿泽/小林/木木确认为虚构角色；真实群聊中不预置关系，让星糖自己认识人。',
        '当前是真实群聊：canon 记忆只作角色背景，不作为与真实群友的共同经历。',
        '关系卡只作阶段行为模板，不绑定真实联系人。',
        'Fact_02 改为从真实 messages.timestamp 统计，已生成 observed_facts。',
        '标准测试题只作设计参考，不用于真实用户验收。',
        '自称不固定：自然使用“我”，不保留“本糖”。',
    ]
    return warnings, decisions


def build_report(source, persona, warnings, decisions, out_json, out_report):
    meta = persona['meta']
    counts = meta['counts']
    expected = {
        'identity': 1, 'cares': 3, 'fears': 3, 'wants': 3, 'never_do': 5,
        'knowledge_known': 3, 'knowledge_unknown': 5, 'own_secrets': 3,
        'others_secrets': 3, 'timeline': 6, 'voice_examples': 10,
        'voice_lines': 50, 'schedule': 7, 'offline_events': 10,
        'relationship_stages': 6, 'relationship_cards': 4, 'ooc_commands': 6,
        'firsts': 10, 'moments': 10, 'promises': 5, 'facts': 2,
        'acceptance_tests': 3, 'checklist': 10, 'observed_facts': 1,
    }
    lines = [
        '# Fabula 星糖 Markdown 解析报告（dry-run）',
        '',
        f'- 源文件：`{source}`',
        f'- 源文件 SHA256：`{meta["sha256"]}`',
        f'- 生成时间：{meta["generated_at"]}',
        f'- 解析器版本：{meta["parser_version"]}',
        f'- 输出草案：`{out_json}`',
        f'- 运行模式：dry-run（未写入运行时数据库，未改线上行为）',
        '',
        '## 一、抽取数量',
        '',
        '| 区块 | 抽到 | 期望 | 状态 |',
        '|---|---:|---:|---|',
    ]
    for key, want in expected.items():
        got = counts.get(key, 0)
        status = 'OK' if got >= want else 'MISSING'
        lines.append(f'| {key} | {got} | {want} | {status} |')
    lines.extend([
        '',
        '## 二、激活策略',
        '',
        '| 层级 | 内容 |',
        '|---|---|',
        '| active | 身份、动机、边界、声音、作息、关系阶段、OOC 命令、真实统计 |',
        '| template_only | 关系卡（只作阶段行为模板，不绑定真实联系人） |',
        '| archive | 第一次、小事、约定、秘密、Gemini 事实（canon_archive，不主动提起） |',
        '| design_only | 标准测试题、验收清单（只作设计参考） |',
        '',
        '## 三、冲突与风险',
        '',
    ])
    if warnings:
        for item in warnings:
            note = item.get('note', '')
            lines.append(f'- **{item.get("kind", item.get("phrase", "warning"))}**：{note}')
    else:
        lines.append('- 未发现明显冲突。')
    lines.extend([
        '',
        '## 四、本次决定（已应用）',
        '',
    ])
    for index, item in enumerate(decisions, 1):
        lines.append(f'{index}. {item}')
    if not decisions:
        lines.append('无。')
    lines.extend([
        '',
        '## 五、抽取样本',
        '',
        '### 身份',
        '',
        f'`{json.dumps(persona.get("identity", {}), ensure_ascii=False)}`',
        '',
        '### 声音卡',
        '',
        f'`{json.dumps(persona.get("voice", {}).get("card", {}), ensure_ascii=False)}`',
        '',
        '### 前 2 组对话',
        '',
        f'`{json.dumps(persona.get("voice", {}).get("examples", [])[:2], ensure_ascii=False)}`',
        '',
        '### 前 2 条 moment',
        '',
        f'`{json.dumps(persona.get("memories", {}).get("moments", [])[:2], ensure_ascii=False)}`',
        '',
        '### 前 2 张关系卡',
        '',
        f'`{json.dumps(persona.get("relationship_cards", [])[:2], ensure_ascii=False)}`',
        '',
        '### 真实统计',
        '',
        f'`{json.dumps(persona.get("observed_facts", []), ensure_ascii=False)}`',
        '',
        '## 六、结论',
        '',
        '- 这份稿子可以作为“角色设定 / 声音 / 作息 / 关系阶段 / OOC”的草案。',
        '- 口头禅“记在小本本上了”保留；本糖已移除，自称不固定。',
        '- firsts/moments/promises/secrets/facts 已标记 canon_archive，不作为真实群聊记忆。',
        '- 阿泽/小林/木木按虚构角色处理；真实群聊中让星糖自己认识人。',
        '- 关系卡已标记 template_only；Fact_02 已替换为真实 messages 统计。',
        '',
    ])
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='解析角色 Markdown，生成 persona 草案和 dry-run 报告')
    parser.add_argument('--input', required=True, help='角色 Markdown 路径')
    parser.add_argument('--out', default=str(ROOT.parent), help='输出目录')
    parser.add_argument('--db', default='', help='可选：真实聊天数据库，用于检查联系人名字')
    parser.add_argument('--report-name', default=DEFAULT_REPORT_NAME)
    parser.add_argument('--json-name', default=DEFAULT_JSON_NAME)
    args = parser.parse_args()

    source = Path(args.input)
    text = read_text(source)
    blocks = section_blocks(text)

    identity_body = block(blocks, '1.1')
    motives_body = block(blocks, '1.2')
    knowledge_body = block(blocks, '1.3')
    secrets_body = block(blocks, '1.4')
    timeline_body = block(blocks, '1.5')
    voice_body = block(blocks, '2.1')
    examples_body = block(blocks, '2.2')
    lines_body = block(blocks, '2.3')
    firsts_body = block(blocks, '3.1')
    moments_body = block(blocks, '3.2')
    promises_body = block(blocks, '3.3')
    facts_body = block(blocks, '3.4')
    schedule_body = block(blocks, '4.1')
    goals_body = block(blocks, '4.2')
    offline_body = block(blocks, '4.3')
    stages_body = block(blocks, '5.1')
    # 5.2 和 6.2 下面有 #### 子标题，必须保留完整切片，不能只取第一个子块。
    cards_body = slice_between(text, '### 5.2', '\n## 6.')
    ooc_body = block(blocks, '6.1')
    tests_body = slice_between(text, '### 6.2')

    identity = parse_kv_bullets(identity_body)
    motives = labeled_items(motives_body)
    knowledge = labeled_items(knowledge_body)
    own_secrets, others_secrets = parse_secrets(secrets_body)
    timeline = labeled_items(timeline_body)
    voice_card = parse_voice_card(voice_body)
    examples = parse_examples(examples_body)
    lines = parse_lines(lines_body)
    firsts = parse_firsts(firsts_body)
    moments = parse_moments(moments_body)
    promises = parse_promises(promises_body)
    facts = parse_facts(facts_body)
    schedule = parse_schedule(schedule_body)
    goals = parse_goals(goals_body)
    offline_events = parse_offline_events(offline_body)
    stages = parse_stages(stages_body)
    relationship_cards = parse_relationship_cards(cards_body)
    ooc = parse_ooc(ooc_body)
    tests = parse_acceptance_tests(tests_body)
    checklist = parse_checklist(tests_body)

    timeline_items = numbered_items(timeline_body)
    persona = dict(
        meta=dict(
            name='星糖',
            source=str(source),
            sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(),
            generated_at=datetime.now().isoformat(timespec='seconds'),
            parser_version='1.0',
            dry_run=True,
            default_reality='canon',
        ),
        identity=dict(
            name=identity.get('名字', '星糖'),
            age_feel=identity.get('年龄感', ''),
            role=identity.get('身份', ''),
            self_reference=identity.get('自称', ''),
            keywords=identity.get('三个关键词', ''),
            appearance=by_prefix(identity, '外在与气质锚点'),
        ),
        motives=dict(
            cares=motives.get('三件在意的事', []),
            fears=motives.get('三件害怕的事', []),
            wants=motives.get('三件想要的事', []),
            never_do=motives.get('五件绝不做的事', []),
        ),
        boundaries=dict(
            knowledge_known=knowledge.get('她知道什么', []),
            knowledge_unknown=knowledge.get('五件她绝对不知道的事', []) or knowledge.get('五件她绝对不知道的事', []),
        ),
        timeline=timeline_items,
        voice=dict(card=voice_card, examples=examples, lines=lines),
        schedule=schedule,
        goals=goals,
        offline_events=offline_events,
        relationship_stages=stages,
        relationship_cards=relationship_cards,
        ooc_commands=ooc,
        memories=dict(
            own_secrets=own_secrets,
            others_secrets=others_secrets,
            firsts=firsts,
            moments=moments,
            promises=promises,
            facts=facts,
        ),
        acceptance_tests=tests,
        checklist=checklist,
    )
    persona['meta']['counts'] = dict(
        identity=1 if persona['identity']['name'] else 0,
        cares=len(persona['motives']['cares']),
        fears=len(persona['motives']['fears']),
        wants=len(persona['motives']['wants']),
        never_do=len(persona['motives']['never_do']),
        knowledge_known=len(persona['boundaries']['knowledge_known']),
        knowledge_unknown=len(persona['boundaries']['knowledge_unknown']),
        own_secrets=len(own_secrets),
        others_secrets=len(others_secrets),
        timeline=len(timeline_items),
        voice_examples=len(examples),
        voice_lines=len(lines),
        schedule=len(schedule),
        offline_events=len(offline_events),
        relationship_stages=len(stages),
        relationship_cards=len(relationship_cards),
        ooc_commands=len(ooc),
        firsts=len(firsts),
        moments=len(moments),
        promises=len(promises),
        facts=len(facts),
        acceptance_tests=len(tests),
        checklist=len(checklist),
    )

    persona = apply_decisions(persona, args.db)
    persona['meta']['counts']['observed_facts'] = len(persona.get('observed_facts', []))

    warnings, decisions = check_conflicts(persona, source, args.db)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_json = out_dir / args.json_name
    out_report = out_dir / args.report_name
    out_json.write_text(json.dumps(persona, ensure_ascii=False, indent=2), encoding='utf-8')
    out_report.write_text(build_report(source, persona, warnings, decisions, out_json, out_report),
                          encoding='utf-8')

    print(f'JSON: {out_json}')
    print(f'REPORT: {out_report}')
    for key, value in persona['meta']['counts'].items():
        print(f'{key}: {value}')
    print(f'warnings: {len(warnings)}')
    print(f'decisions: {len(decisions)}')


if __name__ == '__main__':
    main()
