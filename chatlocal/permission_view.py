"""Read-only explanation of the existing MCP/OneBot permissions.

Nothing here sends a message, writes a file, runs a DSH task, or probes a real
account. Unverifiable capabilities stay unknown/unsupported.
"""
import json
import sqlite3
import time

from .normalize import TZ
from .sqlite_schema import table_exists
from datetime import datetime


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def feature(state, source, reason='', checked_at=None):
    return dict(state=state, source=source, reason=reason or '', checked_at=checked_at or now_iso())


def conversation_kind(value):
    parts = str(value or '').split(':')
    if 'group' in parts:
        return 'group'
    if any(part in ('direct', 'private', 'friend', 'c2c') for part in parts):
        return 'private'
    if any(part in ('channel', 'guild') for part in parts):
        return 'channel'
    return 'unknown'


class PermissionView:
    def __init__(self, access, service=None, root=None):
        self.access = access
        self.service = service
        self.root = root

    def _sessions(self):
        try:
            with self.access.connect() as db:
                if not table_exists(db, 'chat_sessions'):
                    return []
                return [dict(row) for row in db.execute(
                    '''SELECT s.id,s.grant_id,s.conversation_id,s.name,s.active,s.persona_preset,
                       s.persona_name,s.last_contact,g.name connection_name
                       FROM chat_sessions s LEFT JOIN grants g ON s.grant_id=g.id
                       ORDER BY s.active DESC,s.updated DESC''').fetchall()]
        except (sqlite3.Error, OSError, TypeError, AttributeError):
            raise sqlite3.OperationalError('Session status unavailable') from None

    def _service_status(self):
        try:
            return self.service.status() if self.service is not None else dict(
                enabled=False, port=None, running=False, url='', error='MCP 服务尚未安装。')
        except Exception:
            return dict(enabled=False, port=None, running=False, url='',
                        error='MCP 服务状态暂时无法读取。')

    def _receiver_status(self):
        try:
            return self.service.tools.chat.receiver.status() if self.service is not None else dict(
                state='unknown', note='事件接收器尚未安装。')
        except Exception:
            return dict(state='unknown', note='事件接收器状态暂时无法读取。')

    def _settings(self):
        try:
            from .desktop_routes import read_product_settings
            return read_product_settings(self.root) if self.root else read_product_settings()
        except Exception:
            return dict(sender_url='', has_sender_token=False, events_url='', has_events_token=False)

    @staticmethod
    def _scopes(scope):
        all_conversations = scope.get('all_conversations') is True
        items, seen = [], set()
        for pair in ([] if all_conversations else scope.get('conversations') or []):
            try:
                platform, conversation_id = json.loads(pair)
            except (ValueError, TypeError):
                continue
            if not isinstance(platform, str) or not isinstance(conversation_id, str):
                continue
            key = (platform, conversation_id)
            if key in seen:
                continue
            seen.add(key)
            items.append(dict(platform=platform, conversation_id=conversation_id,
                              kind=conversation_kind(conversation_id)))
        groups = sum(1 for item in items if item['kind'] == 'group')
        private = sum(1 for item in items if item['kind'] == 'private')
        return dict(platforms=scope.get('platforms') or [], all_conversations=all_conversations,
                    conversations=items[:100], conversation_count=None if all_conversations else len(items),
                    truncated=len(items) > 100, group_count=None if all_conversations else groups,
                    private_count=None if all_conversations else private,
                    history_start=scope.get('start') or None, history_end=scope.get('end') or None,
                    scope_note=('授权覆盖所选平台全部会话；不展开真实群列表。' if all_conversations
                                else '会话范围来自创建连接时的选择。'))

    @staticmethod
    def _features(scope):
        history = scope.get('all_conversations') is True or bool(scope.get('conversations'))
        features = {name: feature(scope.get(flag) is True, 'mcp grants.scope',
                                  '未授权。' if scope.get(flag) is not True else '仅代表已勾选授权，不证明当前链路或工具可用。')
                    for name, flag in (
                        ('history_media', 'media'),
                        ('file_read', 'prepare'),
                        ('voice_transcribe', 'voice'),
                        ('realtime_messages', 'chat'),
                        ('send_messages', 'send'),
                        ('onebot_control', 'onebot'),
                        ('group_manage', 'manage'),
                        ('chat_images', 'chat_images'),
                        ('send_stickers', 'chat_sticker_send'),
                        ('collect_stickers', 'chat_sticker_collect'),
                        ('message_reactions', 'chat_reactions'),
                    )}
        features['history_read'] = feature(history, 'mcp grants.scope',
                                           '未授权任何历史会话。' if not history else '')
        features.update({
            'web_search': feature('unknown', 'external agent',
                                  'Tulpa 不记录外部 Agent 的联网搜索；无法从人格卡文字推断。'),
            'file_write': feature('unsupported', 'mcp grants.scope',
                                  '现有授权没有任意文件写入开关；未通过写文件检测。'),
            'dsh_tasks': feature('unknown', 'DSH',
                                 'DSH 在工作台外运行，Tulpa 没有其任务或授权状态。'),
        })
        return features

    def status(self):
        service = self._service_status()
        receiver = self._receiver_status()
        settings = self._settings()
        sessions = self._sessions()
        checked = now_iso()
        try:
            listed = self.access.list()
            connections = listed.get('connections', [])
        except (sqlite3.Error, TypeError, AttributeError, ValueError):
            raise sqlite3.OperationalError('Grant status unavailable') from None
        session_map = {}
        for row in sessions:
            session_map.setdefault(row['grant_id'], []).append(dict(
                session_id=row['id'], conversation_id=row['conversation_id'],
                name=row['name'], active=bool(row['active']),
                persona_preset=row.get('persona_preset') or '',
                persona_name=row.get('persona_name') or '',
                last_contact=row.get('last_contact'),
                state=('connected' if row['active'] and time.time() - (row.get('last_contact') or 0) < 90
                       else 'waiting' if row['active'] else 'stopped')))
        result_connections = []
        for grant in connections:
            scope = grant.get('scope') if isinstance(grant.get('scope'), dict) else {}
            revoked = bool(grant.get('revoked'))
            valid = bool(grant.get('valid'))
            # Transport auth checks revocation; historical tools additionally
            # validate source epoch/accounts. Live QQ has its own account pin.
            auth = 'revoked' if revoked else 'authorized'
            unavailable = ('连接已撤销。' if revoked else
                           '历史数据来源绑定已变化；实时会话还需按 chat_account 独立核对。' if not valid else
                           'MCP 服务未运行。' if not service.get('running') else '')
            live_sessions = session_map.get(grant.get('id'), [])
            for session in live_sessions:
                if not session['active']:
                    continue
                if revoked:
                    session['state'] = 'unavailable'
                elif receiver.get('state') != 'connected' or (
                        scope.get('chat_account') and scope['chat_account'] != receiver.get('account')):
                    session['state'] = 'source_unavailable'
            result_connections.append(dict(
                id=grant.get('id'), name=grant.get('name'),
                authorization=dict(state=auth, source='mcp-access.grants',
                                   valid=not revoked, revoked=revoked, checked_at=checked),
                connection=dict(mcp_running=bool(service.get('running')),
                                mcp_url=service.get('url') or '',
                                state='running' if service.get('running') and not revoked else
                                      'stopped' if not service.get('running') else 'invalid',
                                checked_at=checked),
                verification=dict(state='binding_verified' if valid else 'invalid' if not revoked else 'revoked',
                                  source_binding_valid=valid,
                                  source='epoch/account binding',
                                  reason='仅校验历史数据来源和账号绑定；不证明 Agent 已连接或具备实际发送能力。' if valid else unavailable,
                                  checked_at=checked),
                scope=self._scopes(scope),
                control_source='Tulpa 创建的本机 MCP 授权',
                unavailable_reason=unavailable,
                features=self._features(scope),
                live_sessions=live_sessions,
                created_at=grant.get('created_at')))
        components = dict(
            tulpa_mcp=dict(authorization='local_only', connection='running' if service.get('running') else 'stopped',
                           verification='not_applicable', scope=service.get('url') or '',
                           control_source='Tulpa app.state.tulpa_mcp',
                           unavailable_reason=service.get('error') or '',
                           checked_at=checked),
            snowluma_http=dict(authorization='configured' if settings.get('sender_url') else 'not_configured',
                               connection='unverified', verification='unverified',
                               scope='本机 OneBot HTTP', control_source='模型/QQ 设置',
                               unavailable_reason=('已配置但未主动探测；本页不发送真实消息。'
                                                   if settings.get('sender_url') else '未配置 OneBot HTTP。'),
                               checked_at=checked),
            snowluma_events=dict(authorization='configured' if settings.get('events_url') else 'not_configured',
                                 connection=receiver.get('state', 'unknown'),
                                 verification=('verified' if receiver.get('state') == 'connected'
                                               else 'failed' if receiver.get('state') in ('auth_error', 'account_mismatch')
                                               else 'unverified'),
                                 scope='本机 OneBot WebSocket', control_source='SnowLuma 事件接收器',
                                 unavailable_reason=receiver.get('note') or '',
                                 checked_at=checked, account=receiver.get('account') or '',
                                 last_message_at=receiver.get('last_message_at') or 0),
            dsh=dict(authorization='unknown', connection='unknown', verification='unknown',
                     scope='工作台外', control_source='DSH 自身',
                     unavailable_reason='没有 DSH 源码、任务接口或授权数据。', checked_at=checked),
            group_controller=dict(authorization='unknown', connection='unknown', verification='unknown',
                                  scope='工作台内未包含独立控制器', control_source='外部进程',
                                  unavailable_reason='工作台副本内没有独立群聊控制器源码或状态接口。',
                                  checked_at=checked),
        )
        return dict(
            checked_at=checked, timezone='Asia/Shanghai',
            mcp=service, receiver=receiver,
            components=components, connections=result_connections,
            summary=dict(connections=len(result_connections),
                         authorized=sum(1 for row in result_connections if row['authorization']['state'] == 'authorized'),
                         revoked=sum(1 for row in result_connections if row['authorization']['state'] == 'revoked'),
                         invalid=sum(1 for row in result_connections if row['verification']['state'] == 'invalid'),
                         live_sessions=sum(1 for row in sessions if row['active'])),
            disclaimer=('这里只展示 Tulpa 已保存的授权与连接状态。未探测的能力标记 unknown/unverified；'
                        '不会通过发送消息、写文件或执行任务来测试权限，也不从人格卡文字推断权限。'))
