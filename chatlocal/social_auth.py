"""Smallest explicit authorization / approval domain for social contact.

Nothing here replies to a stranger.  A missing row means denied, an expired row
means denied, and the only way to become allowed is an explicit user decision
or a pre-existing MCP grant outside this module.  ``initiate_direct`` is not a
capability and is rejected by name, so an agent cannot talk itself into opening
a private chat.  ``SendGuard`` is the final composition point for the transport
gateway: authorization, driver generation and the one stop revision.
"""
import hashlib
import json
import time
import uuid
from .mcp_access import _runtime_sequence

CAPABILITIES = ('respond_direct', 'group_participate', 'use_tools')
FORBIDDEN = ('initiate_direct',)
SCOPES = ('once', 'timed', 'long')
KINDS = ('direct', 'friend_request')
BACKOFF = (10, 60, 300)
MAX_PENDING_PER_CONTACT = 20
HANDOFF_TTL = 30
HANDOFF_CHECKS = 16
HANDOFF_STATES = ('pending', 'handed', 'failed', 'unknown', 'cancelled')
NOTIFICATION_TEXT = {
    'inbound_approval': '有新的陌生来信待审批，请在 Fabula 的社交授权页查看。'}


def mask(subject):
    value = str(subject or '')
    if value.isdecimal():
        return '****' if len(value) <= 6 else value[:2] + '****' + value[-2:]
    return value[:1] + '****' if value else ''


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class SocialError(ValueError):
    def __init__(self, message, *, status=400, code='invalid_request', **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


class SocialAuth:
    def __init__(self, access, *, clock=time.time, master=None, notify_interval=60):
        self.access, self.clock, self.master = access, clock, master
        self.notify_interval = float(notify_interval)
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS social_authorizations(
                    id TEXT PRIMARY KEY, subject_type TEXT NOT NULL, subject_id TEXT NOT NULL,
                    capability TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL,
                    expires_at REAL NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'operator', created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS social_auth_subject
                    ON social_authorizations(subject_type,subject_id,capability,state);
                CREATE TABLE IF NOT EXISTS approval_requests(
                    id TEXT PRIMARY KEY, subject_type TEXT NOT NULL, subject_id TEXT NOT NULL,
                    capability TEXT NOT NULL, kind TEXT NOT NULL, message_id TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                    cooldown_until REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS approval_requests_state ON approval_requests(state,created);
                CREATE TABLE IF NOT EXISTS master_notifications(
                    id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, event_type TEXT NOT NULL,
                    subject_id TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS master_notifications_due ON master_notifications(state,next_attempt_at);
                CREATE TABLE IF NOT EXISTS send_handoffs(
                    id TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
                    authorization_id TEXT NOT NULL DEFAULT '', subject_type TEXT NOT NULL,
                    subject_id TEXT NOT NULL, capability TEXT NOT NULL,
                    group_id TEXT NOT NULL DEFAULT '', driver TEXT NOT NULL DEFAULT '',
                    generation INTEGER NOT NULL DEFAULT 0, control_revision INTEGER NOT NULL DEFAULT 0,
                    consumed INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0, receipt TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
                    expires REAL NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS send_handoffs_digest ON send_handoffs(request_digest,state);
                CREATE INDEX IF NOT EXISTS send_handoffs_group ON send_handoffs(group_id,state);
            ''')
            if 'receipt' not in {row[1] for row in db.execute('PRAGMA table_info(master_notifications)')}:
                db.execute("ALTER TABLE master_notifications ADD COLUMN receipt TEXT NOT NULL DEFAULT ''")

    # ---- helpers -------------------------------------------------------
    def _guard_capability(self, capability):
        if capability in FORBIDDEN:
            raise SocialError('不能授予主动私聊；陌生人只能等待用户明确批准。', status=422,
                              code='initiate_direct_forbidden')
        if capability not in CAPABILITIES:
            raise SocialError('能力不在允许列表内。', code='invalid_capability')

    def _subject(self, subject_type, subject_id):
        subject_type = str(subject_type or '').strip()
        subject_id = str(subject_id or '').strip()
        if subject_type not in ('contact', 'group'):
            raise SocialError('subject_type 只能是 contact 或 group。')
        if not subject_id or len(subject_id) > 64 or any(c in subject_id for c in '/\\ '):
            raise SocialError('subject_id 无效。')
        return subject_type, subject_id

    def _active(self, db, subject_type, subject_id, capability, now):
        row = db.execute('''SELECT * FROM social_authorizations WHERE subject_type=? AND subject_id=?
                            AND capability=? AND state='active' ORDER BY created DESC LIMIT 1''',
                         (subject_type, subject_id, capability)).fetchone()
        if not row:
            return None
        if row['expires_at'] and row['expires_at'] <= now:
            db.execute("UPDATE social_authorizations SET state='expired',updated=?,revision=revision+1 WHERE id=?",
                       (now, row['id']))
            return None
        return dict(row)

    # ---- authorization -------------------------------------------------
    def authorize(self, subject_type, subject_id, capability, *, now=None):
        """Deny by default; only an unexpired explicit row can say yes."""
        now = self.clock() if now is None else now
        with self.access.connect() as db:
            return self._authorize(db, subject_type, subject_id, capability, now)

    def _authorize(self, db, subject_type, subject_id, capability, now):
        """Same-transaction variant: handoff admission must not open a second lock."""
        if capability in FORBIDDEN:
            return dict(allowed=False, reason='initiate_direct_forbidden', authorization_id=None)
        if capability not in CAPABILITIES:
            return dict(allowed=False, reason='invalid_capability', authorization_id=None)
        subject_type, subject_id = self._subject(subject_type, subject_id)
        row = self._active(db, subject_type, subject_id, capability, now)
        if not row:
            return dict(allowed=False, reason='no_authorization', authorization_id=None)
        return dict(allowed=True, reason='explicit_authorization', authorization_id=row['id'],
                    scope=row['scope'], subject_type=subject_type, subject_id=subject_id,
                    capability=capability, expires_at=row['expires_at'])

    def consume(self, authorization_id, *, subject_type, subject_id, capability):
        """Atomically spend a ``scope=once`` authorization."""
        self._guard_capability(capability)
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._consume(db, authorization_id, subject_type=subject_type,
                                 subject_id=subject_id, capability=capability)

    def _consume(self, db, authorization_id, *, subject_type, subject_id, capability):
        """Same transaction variant used by the handoff boundary."""
        row = db.execute('SELECT * FROM social_authorizations WHERE id=?', (authorization_id,)).fetchone()
        if (not row or row['state'] != 'active' or row['scope'] != 'once'
                or row['subject_type'] != subject_type or row['subject_id'] != subject_id
                or row['capability'] != capability):
            raise SocialError('一次性授权不可用或已使用。', status=409, code='authorization_unavailable')
        changed = db.execute("UPDATE social_authorizations SET state='used',updated=?,revision=revision+1 "
                             "WHERE id=? AND state='active'", (self.clock(), authorization_id)).rowcount
        if not changed:
            raise SocialError('一次性授权已被使用。', status=409, code='authorization_unavailable')
        return dict(consumed=True, authorization_id=authorization_id)

    def authorization(self, authorization_id):
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM social_authorizations WHERE id=?',
                             (authorization_id,)).fetchone()
        return dict(row) if row else None

    @_runtime_sequence()
    def grant(self, body, *, source='operator'):
        if not isinstance(body, dict) or body.get('confirm') is not True:
            raise SocialError('授予授权需要 confirm=true。')
        subject_type, subject_id = self._subject(body.get('subject_type'), body.get('subject_id'))
        capabilities = body.get('capabilities')
        if not isinstance(capabilities, list) or not capabilities or len(capabilities) > len(CAPABILITIES):
            raise SocialError('capabilities 必须是允许范围内的非空数组。')
        capabilities = list(dict.fromkeys(str(item) for item in capabilities))
        for capability in capabilities:
            self._guard_capability(capability)
        scope = body.get('scope', 'timed')
        if scope not in SCOPES:
            raise SocialError('scope 只能是 once、timed 或 long。')
        expires_at = body.get('expires_at', 0)
        if scope == 'timed' and (type(expires_at) not in (int, float) or expires_at <= self.clock()):
            raise SocialError('定时授权需要未来的 expires_at。')
        if type(expires_at) not in (int, float) or expires_at < 0:
            raise SocialError('expires_at 必须是非负时间戳。')
        now = self.clock()
        rows = []
        with self.access.connect() as db:
            for capability in capabilities:
                aid = 'auth-' + uuid.uuid4().hex
                db.execute('''INSERT INTO social_authorizations(id,subject_type,subject_id,capability,scope,state,
                              expires_at,revision,source,created,updated) VALUES(?,?,?,?,?,'active',?,1,?,?,?)''',
                           (aid, subject_type, subject_id, capability, scope,
                            float(expires_at) if scope != 'long' else 0, str(source)[:40], now, now))
                rows.append(dict(id=aid, capability=capability, scope=scope))
        return dict(subject_type=subject_type, subject_id=mask(subject_id), capabilities=rows,
                    scope=scope, expires_at=float(expires_at) if scope != 'long' else 0,
                    note='授权只覆盖所列能力；主动私聊仍被禁止。')

    @_runtime_sequence()
    def revoke(self, authorization_id, body):
        expected = body.get('expected_revision') if isinstance(body, dict) else None
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM social_authorizations WHERE id=?', (authorization_id,)).fetchone()
            if not row:
                raise SocialError('授权不存在。', status=404, code='not_found')
            if expected != row['revision']:
                raise SocialError('授权已被其他人修改，请刷新后重试。', status=409,
                                  code='revision_conflict', current_revision=row['revision'])
            db.execute("UPDATE social_authorizations SET state='revoked',updated=?,revision=revision+1 WHERE id=?",
                       (self.clock(), authorization_id))
        return dict(id=authorization_id, state='revoked', revision=int(row['revision']) + 1,
                    note='撤销后默认拒绝；迟到结果不再发送。')

    def authorizations(self):
        now = self.clock()
        with self.access.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM social_authorizations ORDER BY created DESC LIMIT 200')]
            for row in rows:
                if row['state'] == 'active' and row['expires_at'] and row['expires_at'] <= now:
                    db.execute("UPDATE social_authorizations SET state='expired',updated=?,revision=revision+1 WHERE id=?",
                               (now, row['id']))
                    row['state'] = 'expired'
        return dict(items=[dict(id=row['id'], subject_type=row['subject_type'],
                                subject_id=mask(row['subject_id']), capability=row['capability'],
                                scope=row['scope'], state=row['state'], expires_at=row['expires_at'],
                                revision=row['revision'], created=row['created'])
                           for row in rows], total=len(rows),
                    note='默认拒绝；只列出显式授予与撤销状态。')

    # ---- inbound / approvals -------------------------------------------
    def record_inbound(self, body):
        """Create an approval row only; never reply and never grant."""
        if not isinstance(body, dict):
            raise SocialError('请求体必须是 JSON 对象。')
        kind = body.get('kind')
        if kind not in KINDS:
            raise SocialError('kind 只能是 direct 或 friend_request。')
        subject_type, subject_id = self._subject('contact', body.get('subject_id'))
        message_id = str(body.get('message_id') or '')[:64]
        text = str(body.get('text') or '')[:300]
        now = self.clock()
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            banned = db.execute("SELECT 1 FROM approval_requests WHERE subject_type=? AND subject_id=? "
                                "AND state='banned' LIMIT 1", (subject_type, subject_id)).fetchone()
            pending = db.execute("SELECT * FROM approval_requests WHERE subject_type=? AND subject_id=? "
                                 "AND capability='respond_direct' AND state='pending' ORDER BY created DESC LIMIT 1",
                                 (subject_type, subject_id)).fetchone()
            last = db.execute("SELECT * FROM approval_requests WHERE subject_type=? AND subject_id=? "
                              "ORDER BY created DESC LIMIT 1", (subject_type, subject_id)).fetchone()
            day_count = db.execute("SELECT count(*) FROM approval_requests WHERE subject_type=? AND subject_id=? "
                                   "AND created>? AND state!='expired'",
                                   (subject_type, subject_id, now - 86400)).fetchone()[0]
        if banned:
            return dict(approval_id=None, status='banned', replied=False, notified_targets=0,
                        note='该对象已被永久拒绝；不再申请、不自动回复。')
        if pending:
            return dict(approval_id=pending['id'], status='pending', replied=False, notified_targets=0,
                        deduplicated=True, note='同一对象的待审申请已存在；不重复建单、不自动回复。')
        if last and last['state'] == 'rejected' and last['cooldown_until'] > now:
            return dict(approval_id=None, status='cooldown', replied=False, notified_targets=0,
                        retry_after_seconds=round(last['cooldown_until'] - now, 1),
                        note='刚被拒绝，冷却期内不重复打扰；不自动回复。')
        if day_count >= MAX_PENDING_PER_CONTACT:
            return dict(approval_id=None, status='overflow', replied=False, notified_targets=0,
                        note='该对象 24 小时内申请过多，仅计数不再建单；不自动回复。')
        aid = 'apr-' + uuid.uuid4().hex
        with self.access.connect() as db:
            db.execute('''INSERT INTO approval_requests(id,subject_type,subject_id,capability,kind,message_id,text,
                          state,revision,created,updated) VALUES(?,?,?,'respond_direct',?,?,?,'pending',1,?,?)''',
                       (aid, subject_type, subject_id, kind, message_id, text, now, now))
        notification = self.enqueue_notification(event_key='inbound:' + aid, event_type='inbound_approval',
                                                 subject_id=subject_id)
        return dict(approval_id=aid, status='pending', replied=False,
                    notified_targets=notification['queued'],
                    note='陌生来信只进入审批，不自动回复；通知只发给已启用主人账号。')

    def record_event_inbound(self, event, *, trusted, account):
        """Trusted OneBot event adapter; never trusts a web-supplied nickname."""
        if not isinstance(event, dict):
            raise SocialError('事件必须是 JSON 对象。')
        account = str(account or '').strip()
        self_id = str(event.get('self_id') or '').strip()
        user_id = str(event.get('user_id') or '').strip()
        stamp = event.get('time')
        if (trusted is not True or not account or self_id != account or not user_id
                or type(stamp) not in (int, float)):
            return dict(status='untrusted', approval_id=None, replied=False, notified_targets=0,
                        note='只接受已校验的同账号 OneBot 私聊事件；未信任来源不建审批、不通知。')
        if str(event.get('request_type') or '') == 'friend':
            reference = str(event.get('flag') or '').strip()
            if not reference:
                return dict(status='untrusted', approval_id=None, replied=False,
                            notified_targets=0,
                            note='好友申请缺少稳定编号，不做审批记录。')
            outcome = self.record_inbound(dict(kind='friend_request', subject_id=user_id,
                                               message_id=reference, text=event.get('comment') or ''))
            return dict(outcome, trusted=True, source='onebot')
        message_id = str(event.get('message_id') or '').strip()
        text = event.get('text')
        if str(event.get('message_type') or '') != 'private' or not message_id or text is None:
            return dict(status='untrusted', approval_id=None, replied=False, notified_targets=0,
                        note='只接受已校验的同账号 OneBot 私聊事件；未信任来源不建审批、不通知。')
        outcome = self.record_inbound(dict(kind='direct', subject_id=user_id,
                                           message_id=message_id, text=str(text)[:300]))
        return dict(outcome, trusted=True, source='onebot')

    def approvals(self, status='pending'):
        if status not in ('pending', 'expired', 'all'):
            raise SocialError('status 只能是 pending、expired 或 all。')
        with self.access.connect() as db:
            if status == 'all':
                rows = db.execute('SELECT * FROM approval_requests ORDER BY created DESC LIMIT 200').fetchall()
            else:
                rows = db.execute('SELECT * FROM approval_requests WHERE state=? ORDER BY created DESC LIMIT 200',
                                  (status,)).fetchall()
        return dict(items=[dict(id=row['id'], kind=row['kind'], subject_id=mask(row['subject_id']),
                                capability=row['capability'], state=row['state'],
                                revision=row['revision'], created=row['created'],
                                cooldown_until=row['cooldown_until'], has_text=bool(row['text']))
                           for row in rows], total=len(rows),
                    note='对象已掩码；文本仅标记是否存在，不回显正文。')

    @_runtime_sequence()
    def decide(self, approval_id, body):
        if not isinstance(body, dict):
            raise SocialError('请求体必须是 JSON 对象。')
        action = body.get('action')
        if action not in ('approve', 'reject', 'ban'):
            raise SocialError('action 只能是 approve、reject 或 ban。')
        expected = body.get('expected_revision')
        now = self.clock()
        scope = body.get('scope', 'once')
        if action == 'approve':
            if scope not in SCOPES:
                raise SocialError('scope 只能是 once、timed 或 long。')
            expires_at = body.get('expires_at', 0)
            if scope == 'timed' and (type(expires_at) not in (int, float) or expires_at <= now):
                raise SocialError('定时授权需要未来的 expires_at。')
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM approval_requests WHERE id=?', (approval_id,)).fetchone()
            if not row:
                raise SocialError('审批不存在。', status=404, code='not_found')
            if row['state'] != 'pending':
                # Same action replay returns the original result, no second grant.
                expected_state = {'approve': 'approved', 'reject': 'rejected', 'ban': 'banned'}[action]
                if row['state'] == expected_state:
                    return dict(id=approval_id, state=row['state'], revision=row['revision'],
                                replayed=True, granted=None, backfill=False,
                                note='已处理过的审批不会重复建权。')
                raise SocialError('审批已被其他人处理，请刷新。', status=409,
                                  code='revision_conflict', current_revision=row['revision'])
            if expected != row['revision']:
                raise SocialError('审批已被其他人处理，请刷新。', status=409,
                                  code='revision_conflict', current_revision=row['revision'])
            state = {'approve': 'approved', 'reject': 'rejected', 'ban': 'banned'}[action]
            cooldown = now + 86400 if action == 'reject' else 0
            db.execute('UPDATE approval_requests SET state=?,revision=revision+1,cooldown_until=?,updated=? WHERE id=?',
                       (state, cooldown, now, approval_id))
        granted = None
        if action == 'approve':
            granted = self.grant(dict(subject_type=row['subject_type'], subject_id=row['subject_id'],
                                      capabilities=[row['capability']], scope=scope,
                                      expires_at=body.get('expires_at', 0), confirm=True), source='approval')
        return dict(id=approval_id, state=state, revision=int(row['revision']) + 1,
                    backfill=False, granted=granted,
                    note='批准只影响之后的动作，不补发旧消息；拒绝冷却 24 小时，永久拒绝不再申请。')

    # ---- notifications --------------------------------------------------
    def enqueue_notification(self, *, event_key, event_type, subject_id='', target=''):
        now = self.clock()
        targets = list(self.master.enabled_accounts()) if self.master is not None else []
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            exists = db.execute('SELECT id FROM master_notifications WHERE event_key=?', (event_key,)).fetchone()
            if exists:
                return dict(id=exists['id'], queued=0, deduplicated=True, targets=len(targets))
            last = db.execute("SELECT created FROM master_notifications WHERE event_type=? AND state!='cancelled' "
                              "ORDER BY created DESC LIMIT 1", (event_type,)).fetchone()
            if last and now - last['created'] < self.notify_interval:
                return dict(id=None, queued=0, throttled=True, targets=len(targets))
            nid = 'ntf-' + uuid.uuid4().hex
            db.execute('''INSERT INTO master_notifications(id,event_key,event_type,subject_id,target,state,attempts,
                          next_attempt_at,created,updated) VALUES(?,?,?,?,?,'pending',0,?,?,?)''',
                       (nid, event_key[:120], str(event_type)[:40], str(subject_id)[:64],
                        ','.join(targets), now, now, now))
        return dict(id=nid, queued=len(targets), targets=len(targets),
                    note='通知只是队列意图；目标只取启用主人账号，传输由适配层完成。')

    def notifications(self, due=False):
        now = self.clock()
        with self.access.connect() as db:
            if due:
                rows = db.execute("SELECT * FROM master_notifications WHERE state='pending' AND next_attempt_at<=? "
                                  "ORDER BY created LIMIT 100", (now,)).fetchall()
            else:
                rows = db.execute('SELECT * FROM master_notifications ORDER BY created DESC LIMIT 100').fetchall()
        return dict(items=[dict(id=row['id'], event_type=row['event_type'], subject_id=mask(row['subject_id']),
                                targets=len([x for x in row['target'].split(',') if x]),
                                state=row['state'], attempts=row['attempts'],
                                next_attempt_at=row['next_attempt_at'], last_error=row['last_error'],
                                has_receipt=bool(row['receipt']))
                           for row in rows], total=len(rows),
                    note='不显示原始 QQ 号；失败有限退避后转为本地待办。')

    def notification_payload(self, notification_id):
        """Raw targets and fixed text; only for the local transport adapter."""
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM master_notifications WHERE id=?', (notification_id,)).fetchone()
        if not row:
            raise SocialError('通知不存在。', status=404, code='not_found')
        text = NOTIFICATION_TEXT.get(row['event_type'], '')
        targets = [value for value in row['target'].split(',') if value]
        return dict(id=notification_id, event_key=row['event_key'], event_type=row['event_type'],
                    subject_id=row['subject_id'], targets=targets, text=text,
                    ready=bool(text) and row['state'] == 'pending', state=row['state'],
                    attempts=row['attempts'],
                    note='目标账号与固定文字仅供本地传输适配层；不得进入网页响应或模型上下文。')

    def _finish_notification(self, notification_id, *, sent, receipt='', error=''):
        now = self.clock()
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM master_notifications WHERE id=?', (notification_id,)).fetchone()
            if not row:
                raise SocialError('通知不存在。', status=404, code='not_found')
            if row['state'] != 'pending':
                return dict(id=notification_id, state=row['state'], attempts=row['attempts'],
                            replayed=True, retry_allowed=False,
                            note='已结束的通知不重复改变状态。')
            attempts = int(row['attempts']) + 1
            if sent:
                state, delay = 'sent', 0
            elif attempts > len(BACKOFF):
                state, delay = 'failed', 0
            else:
                state, delay = 'pending', BACKOFF[attempts - 1]
            db.execute('UPDATE master_notifications SET state=?,attempts=?,next_attempt_at=?,last_error=?,'
                       'receipt=?,updated=? WHERE id=?',
                       (state, attempts, now + delay, str(error or '')[:200],
                        str(receipt or '')[:120], now, notification_id))
        return dict(id=notification_id, state=state, attempts=attempts,
                    next_attempt_at=round(now + delay, 1) if delay else 0,
                    note='失败按 10/60/300 秒退避，最多 3 次后转本地待办。' if delay else '状态已记录。')

    def deliver(self, notification_id, receipt):
        """Trusted transport receipt is the only way to mark a notification sent."""
        if not isinstance(receipt, dict):
            raise SocialError('receipt 必须是 JSON 对象。')
        if receipt.get('unknown'):
            with self.access.connect() as db:
                db.execute("UPDATE master_notifications SET state='unknown',last_error=?,updated=? "
                           "WHERE id=? AND state='pending'",
                           (str(receipt['error'])[:200], self.clock(), notification_id))
            return dict(id=notification_id, state='unknown', retry_allowed=False)
        if receipt.get('ok') is True:
            if not str(receipt.get('message_id') or '').strip():
                raise SocialError('可信送达回执缺少 message_id。', status=400,
                                  code='receipt_required')
            return self._finish_notification(notification_id, sent=True,
                                             receipt=str(receipt.get('message_id')))
        return self._finish_notification(notification_id, sent=False,
                                         error=str(receipt.get('error') or 'transport_failed'))

    def attempt(self, notification_id, body):
        body = body or {}
        result = body.get('result')
        if result not in ('sent', 'failed'):
            raise SocialError('result 只能是 sent 或 failed。')
        if result == 'sent':
            receipt = body.get('receipt')
            if not (isinstance(receipt, dict) and receipt.get('ok') is True
                    and str(receipt.get('message_id') or '').strip()):
                raise SocialError('sent 需要可信传输回执；网页请求不能自行声明送达。',
                                  status=400, code='receipt_required')
            return self.deliver(notification_id, receipt)
        return self._finish_notification(notification_id, sent=False,
                                         error=str(body.get('error') or 'transport_failed'))


class SendGuard:
    """Final composition used before one physical handoff.

    ``check`` stays for compatibility.  ``begin`` reserves one handoff token,
    ``recheck`` is called before every physical chunk, and ``complete`` only
    records a trusted transport receipt; a web request cannot claim delivery.
    """

    VOLATILE = ('ttl_seconds', 'consume_once', 'control', 'handoff_id', 'now')

    def __init__(self, social, control=None, owners=None):
        self.social, self.control, self.owners = social, control, owners

    @classmethod
    def digest(cls, request):
        payload = {key: cls._canonical(value) for key, value in request.items()
                   if key not in cls.VOLATILE}
        return hashlib.sha256(dump(payload).encode('utf-8')).hexdigest()

    @classmethod
    def _canonical(cls, value):
        if isinstance(value, dict):
            return {str(key): cls._canonical(item)
                    for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
        if isinstance(value, (list, tuple)):
            return [cls._canonical(item) for item in value]
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        return str(value)

    @staticmethod
    def _revision(control):
        if control is None:
            return 0
        value = control.get('revision', 0) if isinstance(control, dict) else getattr(control, 'revision', 0)
        if callable(value):
            value = value()
        return int(value or 0)

    def check(self, request):
        if request.get('capability') in FORBIDDEN:
            return dict(allowed=False, reason='initiate_direct_forbidden', authorization_id=None)
        if self.control is not None:
            try:
                self.control.check(conversation_id=request.get('group_id') or None)
            except Exception as exc:
                code = getattr(exc, 'code', 'stop_changed')
                return dict(allowed=False, reason=str(code), authorization_id=None)
        if self.owners is not None and request.get('driver'):
            verdict = self.owners.check(request.get('group_id'), request.get('driver'),
                                        request.get('generation'), request.get('control'))
            if not verdict['allowed']:
                return dict(allowed=False, reason=verdict['reason'], authorization_id=None)
        verdict = self.social.authorize(request.get('subject_type', 'contact'),
                                        request.get('subject_id', ''),
                                        request.get('capability', ''))
        if verdict.get('allowed') and request.get('consume_once') and verdict.get('scope') == 'once':
            try:
                self.social.consume(verdict['authorization_id'],
                                    subject_type=request.get('subject_type', 'contact'),
                                    subject_id=request.get('subject_id', ''),
                                    capability=request.get('capability', ''))
            except SocialError:
                return dict(allowed=False, reason='authorization_unavailable', authorization_id=None)
            verdict = dict(verdict, consumed=True)
        return verdict

    def begin(self, request):
        """Reserve one handoff token; same digest never consumes twice."""
        if not isinstance(request, dict):
            raise SocialError('请求体必须是 JSON 对象。')
        if request.get('capability') in FORBIDDEN:
            return dict(allowed=False, reason='initiate_direct_forbidden',
                        authorization_id=None, handoff_id=None)
        capability = request.get('capability')
        subject_type = request.get('subject_type', 'contact')
        subject_id = str(request.get('subject_id') or '')
        group_id = str(request.get('group_id') or '')
        driver = str(request.get('driver') or '')
        generation = request.get('generation')
        control = request.get('control')
        if self.control is not None:
            try:
                self.control.check(conversation_id=group_id or None)
            except Exception as exc:
                return dict(allowed=False, reason=str(getattr(exc, 'code', 'stop_changed')),
                            authorization_id=None, handoff_id=None)
        if self.owners is not None and driver:
            verdict = self.owners.check(group_id, driver, generation, control)
            if not verdict['allowed']:
                return dict(allowed=False, reason=verdict['reason'],
                            authorization_id=None, handoff_id=None)
        digest = self.digest(request)
        now = self.social.clock()
        try:
            ttl = float(request.get('ttl_seconds', HANDOFF_TTL))
        except (TypeError, ValueError):
            ttl = float(HANDOFF_TTL)
        if ttl != ttl or ttl <= 0:
            ttl = float(HANDOFF_TTL)
        ttl = min(ttl, 300.0)
        with self.social.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            pending = db.execute("SELECT * FROM send_handoffs WHERE request_digest=? AND state='pending' "
                                 "ORDER BY created DESC LIMIT 1", (digest,)).fetchone()
            if pending and pending['expires'] > now:
                return dict(allowed=True, reason='replayed', handoff_id=pending['id'], replayed=True,
                            send_allowed=False, authorization_id=pending['authorization_id'],
                            subject_type=pending['subject_type'], capability=pending['capability'],
                            remaining_seconds=round(pending['expires'] - now, 1),
                            note='同一请求已有待发送交接；不重复消费授权、不重复发送。')
            if pending:
                db.execute("UPDATE send_handoffs SET state='cancelled',reason='expired',updated=? WHERE id=?",
                           (now, pending['id']))
            verdict = self.social._authorize(db, subject_type, subject_id, capability, now)
            if not verdict.get('allowed'):
                return dict(allowed=False, reason=verdict.get('reason') or 'no_authorization',
                            authorization_id=None, handoff_id=None)
            authorization_id = verdict.get('authorization_id') or ''
            consumed = 0
            if request.get('consume_once') and verdict.get('scope') == 'once':
                self.social._consume(db, authorization_id, subject_type=subject_type,
                                     subject_id=subject_id, capability=capability)
                consumed = 1
            handoff_id = 'hnd-' + uuid.uuid4().hex
            db.execute('''INSERT INTO send_handoffs(id,request_digest,authorization_id,subject_type,
                          subject_id,capability,group_id,driver,generation,control_revision,consumed,state,
                          attempts,receipt,reason,created,updated,expires)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',0,'','',?,?,?)''',
                       (handoff_id, digest, authorization_id, subject_type, subject_id, capability,
                        group_id, driver, generation if type(generation) is int else 0,
                        self._revision(control), consumed, now, now, now + ttl))
        return dict(allowed=True, reason='ok', handoff_id=handoff_id, replayed=False,
                    send_allowed=True, authorization_id=authorization_id, consumed=bool(consumed),
                    subject_type=subject_type, capability=capability,
                    remaining_seconds=round(ttl, 1),
                    note='交接令牌已预留；每次物理发送前仍须 recheck，送达须带可信回执。')

    def recheck(self, request, handoff_id):
        """Re-verify immediately before each physical chunk; never resurrects old results."""
        if not isinstance(request, dict):
            raise SocialError('请求体必须是 JSON 对象。')
        handoff_id = str(handoff_id or '').strip()
        now = self.social.clock()
        with self.social.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM send_handoffs WHERE id=?', (handoff_id,)).fetchone()
            if not row:
                return dict(allowed=False, reason='handoff_not_found', handoff_id=None,
                            retry_allowed=False)
            if row['state'] != 'pending':
                return dict(allowed=False, reason='handoff_' + row['state'], handoff_id=handoff_id,
                            retry_allowed=False)
            if row['expires'] <= now:
                db.execute("UPDATE send_handoffs SET state='cancelled',reason='expired',updated=? WHERE id=?",
                           (now, handoff_id))
                return dict(allowed=False, reason='handoff_expired', handoff_id=handoff_id,
                            retry_allowed=False)
            if int(row['attempts']) >= HANDOFF_CHECKS:
                db.execute("UPDATE send_handoffs SET state='cancelled',reason='attempts_exhausted',"
                           "updated=? WHERE id=?", (now, handoff_id))
                return dict(allowed=False, reason='handoff_attempts_exhausted', handoff_id=handoff_id,
                            retry_allowed=False)
            if self.digest(request) != row['request_digest']:
                return dict(allowed=False, reason='request_changed', handoff_id=handoff_id,
                            retry_allowed=True)
            control = request.get('control')
            if self._revision(control) != int(row['control_revision']):
                self._cancel(db, handoff_id, 'stop_changed', now)
                return dict(allowed=False, reason='stop_changed', handoff_id=handoff_id,
                            retry_allowed=False)
            if self.control is not None:
                try:
                    self.control.check(conversation_id=row['group_id'] or None)
                except Exception as exc:
                    reason = str(getattr(exc, 'code', 'stop_changed'))
                    if reason in ('emergency_stop', 'stop_changed'):
                        self._cancel(db, handoff_id, reason, now)
                        return dict(allowed=False, reason=reason, handoff_id=handoff_id,
                                    retry_allowed=False)
                    return dict(allowed=False, reason=reason, handoff_id=handoff_id,
                                retry_allowed=True)
            if self.owners is not None and row['driver']:
                verdict = self.owners.check(row['group_id'], row['driver'],
                                            int(row['generation']), control)
                if not verdict['allowed']:
                    self._cancel(db, handoff_id, verdict['reason'], now)
                    return dict(allowed=False, reason=verdict['reason'], handoff_id=handoff_id,
                                retry_allowed=False)
            authorized, reason = self._authorization_ok(row, db)
            if not authorized:
                if reason in ('authorization_revoked', 'authorization_unavailable'):
                    self._cancel(db, handoff_id, reason, now)
                return dict(allowed=False, reason=reason, handoff_id=handoff_id,
                            retry_allowed=reason not in ('authorization_revoked', 'authorization_unavailable'))
            db.execute('UPDATE send_handoffs SET attempts=attempts+1,updated=? WHERE id=? AND state=?',
                       (now, handoff_id, 'pending'))
        return dict(allowed=True, reason='ok', handoff_id=handoff_id,
                    remaining_seconds=round(row['expires'] - now, 1),
                    attempts=int(row['attempts']) + 1, retry_allowed=True,
                    note='仍在本代次、停止修订与授权范围内；可以继续下一分块。')

    @staticmethod
    def _cancel(db, handoff_id, reason, now):
        db.execute("UPDATE send_handoffs SET state='cancelled',reason=?,updated=? WHERE id=? AND state='pending'",
                   (str(reason)[:80], now, handoff_id))

    def _authorization_ok(self, row, db=None):
        if row['consumed']:
            auth = self.social.authorization(row['authorization_id']) if row['authorization_id'] else None
            if auth and auth['state'] == 'used':
                return True, 'consumed_once'
            if auth and auth['state'] == 'revoked':
                return False, 'authorization_revoked'
            return False, 'authorization_unavailable'
        if db is not None:
            verdict = self.social._authorize(db, row['subject_type'], row['subject_id'],
                                             row['capability'], self.social.clock())
        else:
            verdict = self.social.authorize(row['subject_type'], row['subject_id'], row['capability'])
        if not verdict.get('allowed'):
            reason = verdict.get('reason') or 'no_authorization'
            if reason in ('no_authorization', 'initiate_direct_forbidden'):
                return False, 'authorization_revoked' if reason == 'no_authorization' else reason
            return False, reason
        if row['authorization_id'] and verdict.get('authorization_id') != row['authorization_id']:
            return False, 'authorization_changed'
        return True, verdict.get('reason') or 'ok'

    def complete(self, handoff_id, body):
        """Record one terminal state; handed requires a trusted transport receipt."""
        body = body or {}
        status = body.get('status')
        if status not in ('handed', 'failed', 'unknown', 'cancelled'):
            raise SocialError('status 只能是 handed、failed、unknown 或 cancelled。')
        receipt = ''
        if status == 'handed':
            proof = body.get('receipt')
            if not (isinstance(proof, dict) and proof.get('ok') is True
                    and str(proof.get('message_id') or '').strip()):
                raise SocialError('handed 需要可信传输回执。', status=400, code='receipt_required')
            receipt = str(proof.get('message_id'))[:120]
        handoff_id = str(handoff_id or '').strip()
        now = self.social.clock()
        with self.social.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM send_handoffs WHERE id=?', (handoff_id,)).fetchone()
            if not row:
                raise SocialError('交接不存在。', status=404, code='not_found')
            if row['state'] != 'pending':
                return dict(handoff_id=handoff_id, state=row['state'], replayed=True,
                            retry_allowed=False, note='交接已结束，不重复改变状态。')
            reason = str(body.get('error') or body.get('reason') or '')[:80]
            db.execute('UPDATE send_handoffs SET state=?,receipt=?,reason=?,updated=? '
                       'WHERE id=? AND state=?',
                       (status, receipt, reason, now, handoff_id, 'pending'))
        return dict(handoff_id=handoff_id, status=status, state=status, replayed=False,
                    retry_allowed=False,
                    note='已记录终态；unknown 不提供重发，已交给传输的结果不可撤回。')

    @_runtime_sequence()
    def invalidate(self, reason, *, authorization_id='', group_id=''):
        """Cancel pending handoffs; optionally revoke the authorization in one transaction."""
        reason = str(reason or 'invalidated')[:80]
        now = self.social.clock()
        with self.social.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            revoked = 0
            if authorization_id:
                revoked = db.execute("UPDATE social_authorizations SET state='revoked',updated=?,"
                                     "revision=revision+1 WHERE id=? AND state='active'",
                                     (now, authorization_id)).rowcount
            clauses, values = ["state='pending'"], []
            if authorization_id:
                clauses.append('authorization_id=?')
                values.append(authorization_id)
            if group_id:
                clauses.append('group_id=?')
                values.append(str(group_id))
            count = db.execute("UPDATE send_handoffs SET state='cancelled',reason=?,updated=? WHERE " +
                               " AND ".join(clauses), (reason, now, *values)).rowcount
        return dict(invalidated=count, authorization_revoked=bool(revoked), reason=reason,
                    note='已取消的交接不会因停止恢复或驱动重新切换而复活。')
