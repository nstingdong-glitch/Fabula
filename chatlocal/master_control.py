"""Verified master-account commands on the local high-priority path.

Identity comes only from the real OneBot group event ``user_id`` and an
explicitly enabled master account. Nicknames, quotations, forwarded content
and phrases such as "主人说" never grant authority. Commands are anchored
short phrases; ordinary chat is not executed.
"""
import json
import math
import os
import re
import time
import uuid
from pathlib import Path

from .runtime_control import ControlBlocked, control_for, metadata
from .persona_identity import address_names

DEFAULT_CONTROLLER_CONFIG = r'D:\QQChatController\qq-controller\config.json'
MAX_TEXT = 60
RULES = [
    ('emergency', r'(急停|紧急停止|马上停|立刻停|立刻停止|马上停止)'),
    ('release', r'(解除急停|结束急停)'),
    ('status', r'(状态|运行状态|现在状态|当前状态|在干嘛|在干什么|情况|进展|进度|汇报)'),
    ('cancel', r'(取消|取消本轮|取消这轮|取消一下|停止本轮|停止这轮|撤回本轮|撤回这轮|撤掉本轮|别发了|不要发了)'),
    ('stop_all', r'(停止|停下|停一下|停|别说了|别聊了|暂停|安静)'),
    ('continue', r'(继续|恢复|接着说|继续聊|接着聊|恢复聊天|解除暂停|恢复运行)'),
]
SCOPE_WORDS = r'(所有会话|全部群|所有群|全部|全局|当前群|这个群|本群|这群|这里)'


def mask(qq):
    qq = str(qq or '')
    if len(qq) <= 6:
        return '****'
    return qq[:2] + '****' + qq[-2:]


class MasterControl:
    def __init__(self, access, *, chat=None, control=None, clock=time.time):
        self.access, self.chat, self.clock = access, chat, clock
        self.control = control or control_for(access)
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS master_accounts(
                    qq TEXT PRIMARY KEY, source TEXT NOT NULL DEFAULT 'explicit',
                    note TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS master_commands(
                    id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, qq TEXT NOT NULL,
                    conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    action TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
                    UNIQUE(conversation_id,message_id));
                CREATE INDEX IF NOT EXISTS master_commands_created ON master_commands(created);
                CREATE TABLE IF NOT EXISTS master_account_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, qq TEXT NOT NULL, kind TEXT NOT NULL,
                    operator TEXT NOT NULL, revision INTEGER NOT NULL, at REAL NOT NULL);
            ''')
            if 'executed' not in {row['name'] for row in db.execute('PRAGMA table_info(master_commands)')}:
                db.execute('ALTER TABLE master_commands ADD COLUMN executed INTEGER')

    # ---- accounts ------------------------------------------------------
    def accounts(self):
        with self.access.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM master_accounts ORDER BY created')]
            audit = [dict(r) for r in db.execute('SELECT * FROM master_account_events ORDER BY id DESC LIMIT 50')]
        return dict(accounts=[dict(qq=mask(r['qq']), enabled=bool(r['enabled']), source=r['source'],
                                   note=r['note'], created=r['created'], updated=r['updated'])
                              for r in rows], total=len(rows),
                    audit=[dict(r, qq=mask(r['qq'])) for r in audit],
                    note='只显示掩码；识别只使用可信 OneBot 事件中的真实 QQ 号。')

    def is_master(self, qq):
        qq = str(qq or '')
        if not qq.isdecimal():
            return False
        with self.access.connect() as db:
            row = db.execute('SELECT enabled FROM master_accounts WHERE qq=?', (qq,)).fetchone()
        return bool(row and row['enabled'])

    def enabled_accounts(self):
        """Raw enabled QQ numbers, only for internal notification targets.

        This is a read view of the one write table; it must never be exposed by
        an HTTP route and never accepts a nickname or a forwarded claim.
        """
        with self.access.connect() as db:
            rows = db.execute('SELECT qq FROM master_accounts WHERE enabled=1 ORDER BY created').fetchall()
        return [str(row['qq']) for row in rows]

    def add_account(self, qq, *, source='explicit', note='', operator=''):
        qq = str(qq or '').strip()
        if not re.fullmatch(r'[1-9][0-9]{4,11}', qq):
            raise ControlBlocked('invalid_qq', '请提供真实 QQ 号（5–12 位数字）；不接受昵称、昵称猜测或转述。')
        now = self.clock()
        with self.access.connect() as db:
            db.execute('INSERT INTO master_accounts(qq,source,note,enabled,created,updated) '
                       'VALUES(?,?,?,1,?,?) ON CONFLICT(qq) DO UPDATE SET source=excluded.source,'
                       'note=excluded.note,enabled=1,updated=excluded.updated',
                       (qq, str(source)[:40], metadata(str(note))[:200], now, now))
            revision = self.control._bump(db)
            db.execute('INSERT INTO master_account_events(qq,kind,operator,revision,at) VALUES(?,?,?,?,?)',
                       (qq, 'enable', metadata(str(operator))[:80], revision, now))
        return dict(qq=mask(qq), enabled=True, source=source, revision=revision,
                    note='已启用；权限变更不会生成新 Token 或新连接。')

    def disable_account(self, qq, *, operator=''):
        qq = str(qq or '').strip()
        if not qq.isdecimal():
            raise ControlBlocked('invalid_qq', '请提供要停用的真实 QQ 号。')
        now = self.clock()
        with self.access.connect() as db:
            changed = db.execute('UPDATE master_accounts SET enabled=0,updated=? WHERE qq=? AND enabled=1',
                                 (now, qq)).rowcount
            revision = self.control._bump(db) if changed else self.control._row(db)['revision']
            if changed:
                db.execute('INSERT INTO master_account_events(qq,kind,operator,revision,at) VALUES(?,?,?,?,?)',
                           (qq, 'disable', metadata(str(operator))[:80], revision, now))
        return dict(qq=mask(qq), enabled=False, changed=bool(changed), revision=revision,
                    note='停用后该号码不再被识别为主人；历史指令记录保留。')

    def import_config(self, path=None, *, operator=''):
        """Read-only import of an existing controller's admin QQ.

        Only ``admin.admin_qq`` is read; credentials are never copied.
        """
        names = [path, os.environ.get('TULPA_MASTER_CONFIG'), DEFAULT_CONTROLLER_CONFIG]
        chosen = next((Path(name) for name in names if name), None)
        if chosen is None:
            raise ControlBlocked('master_config_missing',
                                 '未指定主人配置文件；请设置 TULPA_MASTER_CONFIG 或显式提供 path。')
        if not chosen.is_file():
            raise ControlBlocked('master_config_missing', f'主人配置文件不存在：{chosen}')
        if chosen.stat().st_size > 1024 * 1024:
            raise ControlBlocked('master_config_missing', '主人配置文件过大，未读取。')
        try:
            data = json.loads(chosen.read_text('utf-8-sig'))
        except (OSError, ValueError):
            raise ControlBlocked('master_config_missing', '主人配置文件不是有效的 JSON。') from None
        admin = data.get('admin') if isinstance(data, dict) else None
        qq = admin.get('admin_qq') if isinstance(admin, dict) else None
        if not qq:
            raise ControlBlocked('master_config_missing',
                                 '配置中未找到 admin.admin_qq，未添加任何账号。')
        result = self.add_account(qq, source='controller_config', note=f'导入自 {chosen.name}',
                                  operator=operator)
        result['imported_from'] = chosen.name
        result['note'] = '仅只读导入 admin.admin_qq；未复制凭据、未修改外部配置。'
        return result

    # ---- parsing -------------------------------------------------------
    @staticmethod
    def _text(message, account=''):
        if isinstance(message, str):
            return message[:1000], bool(re.search(r'\[CQ:', message, re.I))
        if not isinstance(message, list):
            return '', False
        parts, forwarded = [], len(message) > 20
        for segment in message[:20]:
            if not isinstance(segment, dict):
                forwarded = True
                continue
            kind = segment.get('type')
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            if kind == 'text':
                parts.append(str(data.get('text', '')))
            elif kind == 'at' and str(data.get('qq', '')) == account:
                continue
            else:
                forwarded = True
        return ''.join(parts)[:1000], forwarded

    @staticmethod
    def _name_prefix():
        names = address_names()
        return r'^(?:' + '|'.join(re.escape(name) for name in names) + r')[，,:：]?'

    def parse(self, text):
        """Anchored short command; returns None for ordinary conversation."""
        if not isinstance(text, str):
            return None
        if re.search(r'\[CQ:', text, re.I):
            return None
        value = text
        value = re.sub(r'\s+', '', value).strip()
        if not value or len(value) > MAX_TEXT:
            return None
        value = re.sub(self._name_prefix(), '', value).strip()
        all_scope = bool(re.search(r'全部|所有群|全部群|所有会话|全局', value))
        local_scope = bool(re.search(r'本群|这个群|这群|这里|当前群', value))
        if all_scope and local_scope:
            return None
        core = re.sub(SCOPE_WORDS, '', value).strip('，。！？!?~～,.、 ')
        trimmed = re.sub(r'(了|吧|啊|呀|哦|嘛|呢)$', '', core).strip('，。！？!?~～,.、 ')
        candidates = [core] + ([trimmed] if trimmed and trimmed != core else [])
        for candidate in candidates:
            if not candidate:
                continue
            for action, pattern in RULES:
                if re.fullmatch(pattern, candidate):
                    scope = 'global' if all_scope or (not local_scope and action in ('emergency', 'release')) else 'group'
                    if action == 'stop_all' and scope == 'group':
                        action = 'stop'
                    if local_scope and action in ('emergency', 'release'):
                        action = 'stop' if action == 'emergency' else 'continue'
                    return dict(action=action, scope=scope, text=metadata(value)[:120])
        return None

    def trusted_identity(self, event, *, cid):
        """Validate event envelope; the owning receiver supplies source trust."""
        if event.get('post_type') != 'message' or event.get('message_type') not in ('group', 'private'):
            return None
        if any(event.get(k) for k in ('virtual', 'is_notify', 'is_system', 'synthetic')):
            return None
        account, qq = str(event.get('self_id', '')), str(event.get('user_id') or '')
        if not re.fullmatch(r'[1-9][0-9]{4,11}', account) or not re.fullmatch(r'[1-9][0-9]{4,11}', qq) or qq == account:
            return None
        sender = event.get('sender') if isinstance(event.get('sender'), dict) else {}
        if sender.get('user_id') is not None and str(sender['user_id']) != qq:
            return None
        peer = str(event.get('group_id') or '') if event['message_type'] == 'group' else qq
        expected = f"{account}:{'group' if event['message_type'] == 'group' else 'direct'}:{peer}"
        stamp = event.get('time')
        if cid != expected or not peer.isascii() or not peer.isdecimal():
            return None
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or not -10 <= self.clock() - stamp <= 120:
            return None
        if not self.is_master(qq):
            return None
        return qq

    def direct_request(self, event, *, cid):
        if not self.trusted_identity(event, cid=cid):
            return False
        text, unsafe = self._text(event.get('message'), str(event['self_id']))
        if unsafe or not text.strip():
            return False
        segments = event.get('message') if isinstance(event.get('message'), list) else []
        addressed = any(isinstance(s, dict) and s.get('type') == 'at'
                        and str((s.get('data') or {}).get('qq', '')) == str(event['self_id'])
                        for s in segments)
        names = '|'.join(re.escape(name) for name in address_names())
        return bool(addressed or re.match(r'^\s*(?:' + names + r')([，,:：\s]|(?=帮我|请|麻烦))|^\s*(帮我|请你|请帮我|麻烦你)', text))

    # ---- execution -----------------------------------------------------
    def _session(self, cid):
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM chat_sessions WHERE active=1 AND conversation_id=?',
                             (cid,)).fetchone()
        return dict(row) if row else None

    def _status(self, cid, session, scope='group'):
        snapshot = self.control.snapshot()
        sid = session['id'] if session else ''
        with self.access.connect() as db:
            plans = db.execute('SELECT count(*) FROM chat_turn_plans WHERE session_id=? '
                               "AND state IN ('READY','WAITING','SENDING')", (sid,)).fetchone()[0]
            actions = db.execute("SELECT count(*) FROM runtime_actions WHERE scope_id=? "
                                 "AND state IN ('PENDING','QUEUED','RUNNING','CANCEL_REQUESTED')",
                                 (cid,)).fetchone()[0]
            active_sessions = db.execute('SELECT count(*) FROM chat_sessions WHERE active=1').fetchone()[0]
            if scope == 'global':
                plans = db.execute("SELECT count(*) FROM chat_turn_plans WHERE state IN ('READY','WAITING','SENDING')").fetchone()[0]
                actions = db.execute("SELECT count(*) FROM runtime_actions WHERE state IN ('PENDING','QUEUED','RUNNING','CANCEL_REQUESTED')").fetchone()[0]
        paused = [p for p in snapshot['pauses']
                  if p['scope_type'] == 'global' or (scope != 'global' and p['scope_id'] in (cid, sid, (session or {}).get('persona_preset')))]
        permission = 'unmanaged'
        if session:
            try:
                grant = self.access.by_id(session['grant_id'], source=False)
                permission = 'valid' if grant['scope'].get('chat') and grant['scope'].get('send') else 'denied'
            except ValueError:
                permission = 'denied'
        state = ('EMERGENCY' if snapshot['emergency'] else 'PAUSED' if paused else
                 'OBSERVING' if snapshot['mode'] == 'observe' else 'MANUAL' if snapshot['mode'] == 'manual' else
                 'PERMISSION_DENIED' if permission == 'denied' else
                 'ACTIVE' if session or (scope == 'global' and active_sessions) else 'NOT_RUNNING')
        return dict(executed=True, state=state,
                    result=dict(emergency=snapshot['emergency'], mode=snapshot['mode'],
                                revision=snapshot['revision'], paused=paused,
                                session=dict(id=sid, active=True, conversation_id=cid) if session else None,
                                queue=dict(plans=plans, actions=actions), active_sessions=active_sessions,
                                permission=permission, budget_state='unmanaged'),
                    note='本地只读状态；权限单独核验，外部预算未接管；未调用模型或等待外部 Agent。')

    def _cancel(self, cid, session, qq):
        sid = session['id'] if session else ''
        plans = self.control.discard_drafts(sid, operator=f'master:{mask(qq)}',
                                            reason='主人指令取消本轮') if sid else dict(cancelled=0)
        with self.access.connect() as db:
            actions = [r['id'] for r in db.execute(
                "SELECT id FROM runtime_actions WHERE scope_id=? AND state IN ('PENDING','QUEUED','RUNNING') AND category NOT IN ('master_command','dsh_dispatch')",
                (cid,))]
        requests = 0
        for aid in actions:
            try:
                if self.control.cancel_action(aid, operator=f'master:{mask(qq)}',
                                              reason='主人指令取消').get('changed'):
                    requests += 1
            except ValueError:
                continue
        if requests:
            state, executed = 'CANCEL_REQUESTED', True
        elif plans['cancelled']:
            state, executed = 'CANCELLED', True
        else:
            state, executed = 'NOT_RUNNING', False
        return dict(executed=executed, state=state,
                    result=dict(cancelled_plans=plans['cancelled'], cancel_requested=requests,
                                related_action_ids=actions[:100], actions_truncated=len(actions) > 100),
                    note='未发草稿已作废；在途发送只请求取消，可能仍会完成，以真实回执为准。')

    def _execute(self, command, cid, qq):
        if not self.is_master(qq):
            raise ValueError('主人授权已撤销，未执行后续动作。')
        action, session = command['action'], self._session(cid)
        sid = session['id'] if session else ''
        if action == 'status':
            return self._status(cid, session, command['scope'])
        if ':direct:' in cid and command['scope'] != 'global':
            return dict(executed=False, state='TARGET_REQUIRED', result={},
                        note='私聊指令未指定目标；请在目标群操作，或明确“全部/全局”，未改任何群状态。')
        if action == 'emergency':
            result = self.control.engage_emergency(operator=f'master:{mask(qq)}',
                                                   reason='主人指令：' + command['text'])
            stopped, cleanup = None, 'not_available'
            if self.chat is not None:
                try:
                    stopped = self.chat.stop_all(reason='主人急停')['stopped']
                    cleanup = 'completed'
                except Exception:
                    cleanup = 'unknown'
            return dict(executed=True, state='STOPPED' if cleanup == 'completed' else 'UNKNOWN',
                        result=dict(emergency=True, revision=result['revision'],
                                    stopped_sessions=stopped, cleanup=cleanup),
                        note='急停已锁存；清理状态以 cleanup 为准，外部控制器/模型/DSH 未接管。')
        if action == 'release':
            result = self.control.release_emergency(operator=f'master:{mask(qq)}',
                                                    reason='主人指令：' + command['text'])
            return dict(executed=True, state='NOT_RUNNING' if result['changed'] else 'NOT_STOPPED',
                        result=dict(emergency=False, revision=result['revision'],
                                    changed=result['changed']),
                        note='已解除急停；聊天不会自动恢复，需要重新继续。')
        if action == 'stop_all':
            result = self.control.pause('global', '', operator=f'master:{mask(qq)}', reason='主人暂停全部 MCP 会话')
            with self.access.connect() as db:
                sessions = [dict(r) for r in db.execute('SELECT * FROM chat_sessions WHERE active=1')]
            for current in sessions:
                self._cancel(current['conversation_id'], current, qq)
            return dict(executed=True, state='PAUSED', result=result,
                        note='已暂停全部 MCP 会话的后续边界；监听保留，项目/DSH 未受管；已发送消息无法撤回。')
        if action == 'stop':
            if self.chat is None:
                return dict(executed=False, state='UNSUPPORTED', result={},
                            note='本进程没有持续聊天控制器，未执行停止。')
            if not session:
                return dict(executed=False, state='NOT_RUNNING', result=dict(stopped=0),
                            note='本群没有运行中的持续聊天；未执行停止。')
            result = self.control.pause('group', cid, operator=f'master:{mask(qq)}', reason='主人暂停本群')
            self._cancel(cid, session, qq)
            return dict(executed=True, state='PAUSED', result=dict(result, session_id=sid),
                        note='已暂停本群并作废未发草稿，监听与其他群/项目保留；在途远端结果仍需核对。')
        if action == 'cancel':
            if command['scope'] == 'global':
                with self.access.connect() as db:
                    sessions = [dict(r) for r in db.execute('SELECT * FROM chat_sessions WHERE active=1')]
                receipts = [self._cancel(current['conversation_id'], current, qq) for current in sessions]
                requested = any(r['state'] == 'CANCEL_REQUESTED' for r in receipts)
                changed = any(r['executed'] for r in receipts)
                return dict(executed=changed, state='CANCEL_REQUESTED' if requested else 'CANCELLED' if changed else 'NOT_RUNNING',
                            result=dict(sessions=[r['result'] for r in receipts]),
                            note='仅取消已明确选中的全部 MCP 待发动作；DSH/项目不受此路径管理，远端结果仍待核对。')
            return self._cancel(cid, session, qq)
        if action == 'continue':
            snapshot = self.control.snapshot()
            if snapshot['emergency']:
                return dict(executed=False, state='EMERGENCY', result=dict(emergency=True),
                            note='全局急停仍在锁存；请先明确“解除急停”，不能伪造继续。')
            if command['scope'] == 'global':
                result = self.control.release_pause('global', '')
                status = self._status(cid, session, 'global')
                return dict(executed=bool(result['changed']), state=status['state'],
                            result=dict(result, current=status['result']), note='仅解除全局暂停，独立分群暂停、权限、预算及故障仍保留；未重启已停止的会话。')
            if any(p['scope_type'] == 'global' for p in snapshot['pauses']):
                return dict(executed=False, state='PAUSED', result=dict(scope='global'),
                            note='全局暂停仍在；请先解除全局暂停。')
            changed = []
            if self.control.release_pause('group', cid)['changed']:
                changed.append('group')
            if sid and self.control.release_pause('session', sid)['changed']:
                changed.append('session')
            if not session:
                return dict(executed=False, state='NOT_RUNNING', result=dict(released=changed),
                            note='会话已停止，不能伪造继续；需要重新开启群聊。')
            status = self._status(cid, session)
            return dict(executed=True, state=status['state'], result=dict(released=changed, session_id=sid, current=status['result']),
                        note='本群暂停已处理；当前状态另行核对，未解除权限、预算、独立暂停或运行模式约束。')
        return dict(executed=False, state='UNSUPPORTED', result={}, note='未支持的指令。')

    def _record(self, command, cid, qq, message_id, result, *, rid, trace):
        now = self.clock()
        result['result'].setdefault('revision', self.control.brief()['revision'])
        with self.access.connect() as db:
            db.execute('UPDATE master_commands SET state=?,result=?,error=?,updated=?,executed=? WHERE id=?',
                       (result['state'], json.dumps(metadata(result['result']), ensure_ascii=False),
                        metadata(str(result['note']))[:300], now,
                        None if result['executed'] is None else int(bool(result['executed'])), rid))
            db.execute('DELETE FROM master_commands WHERE id IN (SELECT id FROM master_commands '
                       'ORDER BY created DESC LIMIT -1 OFFSET 500)')
        try:
            aid = self.control.begin_action('master_command', conversation_id=cid, trace_id=trace,
                                            action_id='master-' + rid,
                                            summary='主人指令 ' + command['action'])
            action_state = ('CANCEL_REQUESTED' if result['state'] == 'CANCEL_REQUESTED' else
                            'UNKNOWN' if result['state'] == 'UNKNOWN' else
                            'SUCCEEDED' if result['executed'] else 'FAILED')
            self.control.finish_action(aid, action_state,
                                       error='' if result['executed'] else result['note'],
                                       detail=dict(action=command['action'], scope=command['scope'],
                                                   state=result['state'], revision=result['result']['revision'],
                                                   related_action_ids=result['result'].get('related_action_ids', [])))
        except Exception:
            pass
        result['command_id'] = rid
        result['trace_id'] = trace
        return result

    def handle(self, event, *, cid):
        """Process one trusted group event. True means it was a master command."""
        qq = self.trusted_identity(event, cid=cid)
        if not qq:
            return False
        text, forwarded = self._text(event.get('message'), str(event['self_id']))
        if forwarded:
            return False
        command = self.parse(text)
        if command is None:
            return False
        if event['message_type'] == 'private' and command['action'] == 'status':
            command['scope'] = 'global'
        message_id = str(event.get('message_id', ''))
        if not re.fullmatch(r'-?[1-9][0-9]{0,19}', message_id):
            return False
        now, rid, trace = self.clock(), uuid.uuid4().hex, uuid.uuid4().hex
        with self.access.connect() as db:
            # Claim the native event before side effects; concurrent/reconnected
            # delivery never re-executes an accepted or uncertain command.
            db.execute('BEGIN IMMEDIATE')
            inserted = db.execute('INSERT OR IGNORE INTO master_commands(id,trace_id,qq,conversation_id,message_id,'
                                  'action,scope,state,text,result,error,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                  (rid, trace, qq, cid, message_id, command['action'], command['scope'],
                                   'ACCEPTED', command['text'], '{}', '仅受理，执行结果待确认；不得自动重放。', now, now)).rowcount
            if not inserted:
                return True
        try:
            result = self._execute(command, cid, qq)
        except Exception as exc:
            result = dict(executed=None, state='UNKNOWN', result={},
                          note=f'本地执行结果未确认：{type(exc).__name__}；不自动重放，不报告成功。')
        self._record(command, cid, qq, message_id, result, rid=rid, trace=trace)
        return True

    def commands(self, *, limit=50):
        limit = max(1, min(int(limit or 50), 200))
        with self.access.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM master_commands ORDER BY created DESC LIMIT ?',
                                                (limit,))]
        for row in rows:
            row['result'] = json.loads(row['result'])
            row['qq'] = mask(row['qq'])
            row['executed'] = None if row['executed'] is None else bool(row['executed'])
        return dict(commands=rows, total=len(rows),
                    note='回执来自真实执行结果；FAILED/NOT_RUNNING 不是已执行。')
