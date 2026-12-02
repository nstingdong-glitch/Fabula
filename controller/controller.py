"""Event-driven OneBot v11 controller. Python 3.10+, standard library only.
No agent loops, no automatic live authorization, no message bodies in audit logs.
"""
from __future__ import annotations
import argparse
import collections
import contextlib
import copy
import datetime as dt
import hashlib
import hmac
import http.server
import json
import logging
import logging.handlers
import math
import os
import pathlib
import queue
import random
import re
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
import fish_policy as fp
import research
import local_trace
import provider_profiles
import model_client
import persona_core
import heartflow
from unified_runtime import (UnifiedRuntime, LoopbackAPI, DisabledTransport, GatewayTransport,
                             RuntimeBlocked, SendUnknown, SendFailed)
from config_loader import (
    CONTEXT_LIMIT,
    MAX_FUTURE_EVENT_SKEW_SECONDS,
    ROOT,
    CST,
    SILENT_REASONS,
    silent_reason,
    day_start,
    digest,
    read_json,
    local_url,
    model_url,
    load_config,
    InstanceLock,
    group_lock_path,
)
from state_store import Audit, Store
from llm_transport import (
    IMAGE_TOKENS_PER_FRAME,
    image_payload_stats,
    estimate_model_input_tokens,
    normalized_usage,
    ModelFailure,
    NoRedirect,
    opener,
    DeepSeek,
    SearchClient,
    SearchBlocked,
    ManagedSearchClient,
)
from onebot_client import (
    Event,
    extract_rich_segments,
    SocialAuth,
    OneBotRejected,
    _face_label,
    OneBot,
    ReadOnlyOneBot,
    StickerIndex,
)
from task_runner import TaskManager, write_private
from prompt_builder import (
    PROMPT_BLOCK_LABELS,
    prompt_blocks,
    load_persona,
    approved_memory,
    PromptBuilderMixin,
)


class Controller(PromptBuilderMixin):
    PRESENCE_REFRESH_SECONDS = 60.0
    def __init__(self, c, store, audit, model=None, sender=None, clock=time.time, rng=None, sleeper=None, searcher=None, runtime=None, persona=None, p203=None, personality_id=None, diagnostics=None, closure=None):
        self.closure = closure
        if closure:store.budget_window=closure.ledger.window
        self.diagnostics = diagnostics
        self.runtime = runtime
        self.p203 = p203
        self.personality_id = personality_id
        self.capabilities = None
        self._silence_streak = {}
        self.heartflow = heartflow.HeartflowTracker(store, clock=clock)
        self.last_runtime_heartbeat = 0
        self.runtime_conversations = ()
        if runtime is not None:
            if runtime.account != str(c['bot_qq']):
                raise RuntimeBlocked('runtime_account_mismatch')
            if c['admin'].get('tasks', {}).get('enabled'):
                required = ('budget_begin', 'budget_start', 'budget_settle',
                            'budget_unknown', 'budget_release')
                if not all(hasattr(runtime, name) for name in required):
                    raise RuntimeBlocked('managed_dsh_gateway_required')
            if runtime.engine is None:
                runtime.register()
            self.runtime_conversations = tuple('qq:group:' + str(g) for g in c['authorized_groups']) + (
                'qq:private:' + str(c['admin']['admin_qq']),)
            runtime.maintain(self.runtime_conversations)
            # No legacy QQ transport remains reachable; the gateway owns writes.
            model = model if model is not None else DisabledTransport()
            sender = GatewayTransport(runtime, account=c['bot_qq'], clock=clock,
                                      reader=ReadOnlyOneBot(c),
                                      reply_groups=c['reply_groups'])
            searcher = (ManagedSearchClient(SearchClient(c), runtime)
                        if c.get('search', {}).get('enabled') else DisabledTransport())
        fp.configure(c)
        research.configure(c)
        self.traces = local_trace.Traces(c, clock)
        self.trace_local = threading.local()
        self.c, self.store, self.audit = c, store, audit
        if getattr(store, 'audit', None) is None:
            with contextlib.suppress(Exception):
                store.audit = audit
        if model is not None and getattr(model, 'audit', None) is None:
            with contextlib.suppress(Exception):
                model.audit = audit
        self.social = SocialAuth(store, clock)
        self.control_qqs = tuple(c['admin'].get('control_qqs') or ())
        self.model, self.sender = model, sender
        self.searcher = searcher or (SearchClient(c) if c.get('search', {}).get('enabled') else None)
        self.clock, self.rng = clock, rng or random.SystemRandom()
        self.stopping = threading.Event()
        self.sleeper = sleeper or self.stopping.wait
        self.source_sha256 = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
        self.module_sha256={module.__name__:hashlib.sha256(pathlib.Path(module.__file__).read_bytes()).hexdigest() for module in (fp,research,local_trace)}
        self.persona = load_persona(c) if persona is None else persona
        self.persona_original = self.persona
        self.persona_core_mode = persona_core.normalize_mode(
            (c.get('behavior') or {}).get('persona_core_mode', 'full'))
        # Product-level daily expression layer; empty means the card alone.
        self.persona_form = ''
        self.mutex = threading.RLock()
        self.ready = threading.Condition(self.mutex)
        self.history = {g: collections.deque(maxlen=CONTEXT_LIMIT) for g in c['authorized_groups']}
        self.private_group = 'private:' + c['admin']['admin_qq']
        self.history[self.private_group] = collections.deque(maxlen=CONTEXT_LIMIT)
        task_cfg = c['admin'].get('tasks') or {}
        sticker_cfg = c.get('stickers') or {}
        self.tasks = TaskManager(c, store, audit, sender, clock,
                                 budget=runtime if task_cfg.get('enabled') else None) if task_cfg.get('enabled') and sender and hasattr(sender, 'send_private_text') else None
        self.stickers = StickerIndex(c, sender) if sticker_cfg.get('enabled') and sender else None
        self.pending = {}
        self.inflight = set()
        self.last_sticker_send = {}
        self.last_sticker_offer = {}
        self.sticker_send_times = {}
        self.sticker_group_cooldown = {}
        self.sticker_last_used = {}
        self.sticker_last_turn = {}
        self.active_events = {}
        self.group_muted_until = {}
        self.group_notices = collections.defaultdict(lambda: collections.deque(maxlen=12))
        self._recalled_mids = set()
        self.counts = collections.Counter()
        self.behavior = fp.Behavior(c, store, self.rng, self.clock, digest)
        self.generation_epoch = 0
        self.sequence = 0
        self.thread = None
        self.last_prune = 0

    def persona_display_name(self):
        """Current role name: live identity row first, then the card heading."""
        capability = getattr(self, 'capabilities', None)
        getter = getattr(capability, 'current_name', None) if capability is not None else None
        if callable(getter):
            try:
                value = str(getter() or '').strip()
                if value:
                    return value
            except (sqlite3.Error, OSError, ValueError, TypeError):
                pass
        try:
            from chatlocal.persona_identity import name_from_prompt
            value = name_from_prompt(getattr(self, 'persona_original', '') or self.persona, '')
            if value:
                return value
        except (ImportError, ValueError, TypeError):
            pass
        return str(self.c.get('persona_name') or '').strip() or '未命名'

    def self_address_names(self):
        """Names that currently address this role, current card name first."""
        capability = getattr(self, 'capabilities', None)
        if capability is not None and callable(getattr(capability, 'self_names', None)):
            try:
                names = list(capability.self_names())
                if names:
                    return names
            except (OSError, ValueError, TypeError):
                pass
        return [self.persona_display_name()]

    def other_address_names(self):
        """Configured names of other bots/members that this persona should not claim."""
        capability = getattr(self, 'capabilities', None)
        if capability is not None and callable(getattr(capability, 'other_names', None)):
            try:
                return list(capability.other_names())
            except (OSError, ValueError, TypeError):
                pass
        behavior = self.c.get('behavior') or {}
        if 'other_names' in behavior:
            return list(behavior.get('other_names') or ())
        return None

    def trace(self, e, event, **fields):
        if event == 'model_failure':
            e.model_failure_code = fields.get('reason', '')
        fields.setdefault('source', 'controller')
        fields.setdefault('stage', getattr(e, 'model_stage', 'candidate'))
        fields.setdefault('model_call_index', getattr(e, 'model_call_index', 0))
        fields.setdefault('reply_origin', getattr(e, 'reply_origin', ''))
        if self.closure and e.record_id:
            try:self.closure.event(e.record_id,event,fields)
            except RuntimeError:self.closure.error='persistent_log_unavailable'
        retained = fields
        if self.diagnostics is not None:
            # The embedded driver keeps metadata even in its ephemeral trace
            # viewer. Full inputs and failed bodies are never retained there.
            retained = {k:v for k,v in fields.items() if k not in
                        ('messages','tools','answer','argument','result','tool_calls','reply_ids')}
            if isinstance(fields.get('answer'), str):
                retained['response_chars'] = len(fields['answer'])
        self.traces.add(digest(e.group+':'+e.mid)[:16],e.group,event,**retained)
        if self.diagnostics is not None:
            self.diagnostics(e, event, fields)

    def _append_thought_step(self, e, step):
        if e is None or not isinstance(step, dict):
            return
        steps = getattr(e, '_thought_steps', None)
        if steps is None:
            steps = []
            e._thought_steps = steps
        if len(steps) < 64:
            steps.append(step)

    def _flush_thought_trace(self, e):
        steps = getattr(e, '_thought_steps', None)
        if not steps:
            return
        recorder = getattr(getattr(self, 'closure', None), 'thoughts', None)
        if recorder is None:
            return
        group_str = str(getattr(e, 'group', '') or '')
        is_private = group_str.startswith('private:')
        group_id = '' if is_private else group_str
        source = group_str if is_private else ('group:' + group_str if group_str else '')
        delivery_state = str(getattr(e, 'delivery_state', '') or '')
        delivery_reason = str(getattr(e, 'delivery_reason', '') or getattr(e, 'last_reason', '') or '')
        native = getattr(e, 'native_media_outcome', None) or {}
        sent_segs = [s for s in (getattr(e, 'delivery_segments', ()) or ()) if isinstance(s, dict) and s.get('state') == 'sent']
        resp_text = str(getattr(e, 'response_text', '') or '').strip()
        action_succeeded = (
            native.get('state') == 'SUCCEEDED'
            or bool(getattr(e, 'reaction_done', False))
            or bool(getattr(e, 'recall_done', False))
            or getattr(e, 'poke_outcome', '') == 'SUCCEEDED'
            or any(
                s.get('kind') == 'tool' and s.get('ok') and s.get('tool') in (
                    'send_group_forward_msg', 'send_profile_like', 'pin_essence_message', 'send_morning_briefing'
                )
                for s in steps
            )
        )
        if delivery_state in ('sent', 'partial') and (sent_segs or resp_text):
            outcome = 'replied'
            out_preview = resp_text or ' '.join(str(s.get('text') or '') for s in sent_segs if s.get('text')).strip()
            if not out_preview and native.get('state') == 'SUCCEEDED':
                out_preview = '[已发送表情包]'
            if getattr(e, 'reply_origin', '') == 'local_fallback':
                fb_reason = delivery_reason or next((s['error'] for s in reversed(steps) if s.get('kind') == 'model' and s.get('error')), 'empty_or_silent')
                delivery_reason = fb_reason
                if not any(s.get('stage') == 'local_fallback' for s in steps):
                    self._append_thought_step(e, dict(
                        kind='decision', stage='local_fallback', stage_label='未产出可用答复 · 触发兜底回复',
                        note=f'模型未返回可发送正文（原因：{fb_reason}），控制器代发了默认安抚语“{out_preview}”。',
                    ))
                    steps = getattr(e, '_thought_steps', steps)
        elif delivery_state == 'unknown' or native.get('state') == 'UNKNOWN':
            outcome = 'incomplete'
            delivery_reason = delivery_reason or 'send_unknown'
            out_preview = ''
        elif action_succeeded and (delivery_reason == 'l1_reaction' or not resp_text):
            outcome = 'action_only'
            out_preview = '[已执行群内动作/表情，未附带文本]'
        elif delivery_reason == 'model_silent' or getattr(e, '_thought_silent', False):
            outcome = 'silent'
            delivery_reason = delivery_reason or 'model_silent'
            out_preview = ''
        elif delivery_reason in (
            'budget_exceeded', 'budget_unavailable', 'command_chatter_reply',
            'superseded_by_sender', 'generation_invalidated', 'stopped',
            'send_allowed', 'send_block', 'stale_queue', 'stale_retry',
        ) or getattr(e, 'superseded', False):
            outcome = 'blocked'
            out_preview = ''
        elif any(s.get('kind') == 'model' and s.get('error') in ('output_truncated', 'model_finish_invalid', 'reasoning_only') for s in steps):
            outcome = 'incomplete'
            if not delivery_reason:
                delivery_reason = next(
                    (s['error'] for s in reversed(steps) if s.get('kind') == 'model' and s.get('error')),
                    'incomplete',
                )
            out_preview = ''
        else:
            outcome = 'failed' if (delivery_reason or any(s.get('kind') == 'model' and s.get('error') for s in steps)) else 'silent'
            out_preview = resp_text if outcome == 'failed' and resp_text else ''

        in_text = str(getattr(e, 'text', '') or '').strip()
        if not in_text and getattr(e, 'topic', False):
            in_text = f"[主动话题：{getattr(e, 'topic_source', '') or '群聊氛围'}]"
        trig = str(getattr(e, 'trigger', '') or ('quiet_topic' if getattr(e, 'topic', False) else 'direct' if getattr(e, 'direct', False) else 'ambient'))
        pk = recorder.record(
            component='group_controller',
            source=source,
            group_id=group_id,
            sender_id=str(getattr(e, 'user', '') or ''),
            sender_name=str(getattr(e, 'sender_name', '') or getattr(e, 'nickname', '') or ''),
            rid=str(getattr(e, 'record_id', '') or ''),
            trace_id=str(getattr(e, 'driver_action', '') or getattr(e, 'record_id', '') or ''),
            trigger=trig,
            model=str((self.c.get('model') or {}).get('name', '') or ''),
            outcome=outcome,
            outcome_reason=delivery_reason,
            input_preview=in_text,
            output_preview=out_preview,
            has_reply=(outcome == 'replied'),
            steps=steps,
            trace_pk=getattr(e, '_thought_trace_pk', None),
        )
        if pk:
            first_write = getattr(e, '_thought_trace_pk', None) is None
            e._thought_trace_pk = pk
            if first_write and self.closure and getattr(e, 'record_id', None):
                try:
                    self.closure.update(e.record_id, thought_trace_id=pk)
                except Exception as exc:
                    self.audit.write('thought_trace_closure_update_failed', record_id=str(getattr(e, 'record_id', '') or ''), exception_type=type(exc).__name__)

    def event_expired(self,e):
        # A fresh admitted media workflow can need several model/tool turns.
        # Queue age must not expire it halfway through useful active work.
        if getattr(e,'media_workflow_active',False) or getattr(e,'web_workflow_active',False):
            return False
        limit = self.c['behavior']['max_event_age_seconds']
        started = getattr(e,'model_started_at',0)
        if started:
            # A reasoning model may legitimately take longer than the queue
            # window. Expiry then runs from the request start with a grace that
            # covers the configured request timeout.
            limit = max(limit, getattr(e,'model_grace_seconds',limit))
            return self.clock()-started>limit
        return self.clock()-e.received>limit

    def generation_block(self,e):
        reason=('superseded_by_sender' if e.superseded else ('generation_invalidated' if e.generation_epoch!=self.generation_epoch else
                ('stopped' if self.stopping.is_set() else self.store.blocked())))
        if not reason and self.closure and self.closure.error:reason='persistent_log_unavailable'
        if not reason and self.closure and getattr(e,'closure_allowed',False) and not e.topic:
            try:
                reason,obj,_=self.closure.object_block(e.group,e.user,record_id=e.record_id)
                if not reason and obj['revision']!=e.emotion_draw.get('object_policy',{}).get('revision',obj['revision']):reason='object_policy_changed'
            except RuntimeError:reason='persistent_log_unavailable'
        if not reason and e.social_revision >= 0:
            try:
                allowed = self.social.can_execute(e.user, e.mid, e.social_revision)
            except (ValueError, sqlite3.Error):
                allowed = False
            if not allowed: reason='social_execution_revoked'
        if not reason and self.social.group_blocked(e.group): reason='master_left_group'
        if not reason and getattr(e, 'recalled_target', False): reason='target_recalled'
        if not reason and getattr(self, 'group_muted_until', {}).get(str(e.group), 0) > self.clock():
            reason='bot_group_muted'
        if not reason and self.capabilities and not self.capabilities.memory_valid(e):
            reason='memory_changed'
        if not reason and self.runtime is not None:
            conversation = ('qq:private:' + e.group.split(':', 1)[1] if e.group.startswith('private:')
                            else 'qq:group:' + e.group)
            check = getattr(self.runtime, 'control_check', None)
            categories = ('send',) + (('proactive_topic' if e.topic else 'proactive_interjection',) if not e.direct else ())
            reason = (check(conversation=conversation, categories=categories) if check else self.runtime.ready_reason())
        if not reason and self.event_expired(e): reason='stale_candidate'
        if reason: self.trace(e,'discarded',reason=reason)
        return reason

    def native_mention_ids(self,e):
        """Only a verified current member addressed by native @/reply is @'d back."""
        candidate = str(getattr(e, 'mention_candidate', '') or '')
        if not candidate or e.topic or e.group.startswith('private:'):
            return ()
        if not self.c['behavior'].get('auto_mention', True):
            return ()
        can_reply = getattr(self.sender, 'can_reply', None)
        if callable(can_reply) and not can_reply(e.group):
            return ()
        verify = getattr(self.sender, 'member_present', None)
        if not callable(verify):
            self.trace(e, 'mention_unavailable', reason='member_lookup_unsupported')
            return ()
        try:
            present = verify(e.group, candidate)
        except Exception:
            present = None
        if present is True:
            return (candidate,)
        self.trace(e, 'mention_verification_failed',
                   reason='not_current_member' if present is False else 'unavailable')
        return ()

    def bind_closure_send_guard(self,e):
        if not self.closure or getattr(e,'closure_send_guard_bound',False):return
        previous=getattr(e,'send_guard',None)
        def local_guard():
            if previous:previous()
            reason=('generation_invalidated' if self.stopping.is_set() or e.generation_epoch!=self.generation_epoch else self.store.blocked())
            if not reason and self.closure.error:reason='persistent_log_unavailable'
            if not reason and self.capabilities and not self.capabilities.memory_valid(e):reason='memory_changed'
            if not reason and not e.topic:
                reason,obj,_=self.closure.object_block(e.group,e.user,record_id=e.record_id)
                old=getattr(e,'emotion_draw',{}).get('object_policy',{})
                if not reason and old and obj['revision']!=old.get('revision'):reason='object_policy_changed'
            if reason:raise RuntimeBlocked(reason)
        e.send_guard=local_guard;e.closure_send_guard_bound=True

    def _bind_gateway_event(self, e, *, defer=False):
        """Ensure GatewayTransport holds e's live guard before pre-reply actions or sends."""
        self.bind_closure_send_guard(e)
        if isinstance(self.sender, GatewayTransport):
            target = (str(getattr(e, 'group', '') or ''), str(getattr(e, 'mid', '') or ''))
            ctx = self.sender._event_context
            if getattr(ctx, 'event', ('', '')) != target or getattr(ctx, 'guard', None) is not getattr(e, 'send_guard', None):
                self.sender.set_event(e)
            if defer:
                ctx.defer_driver_completion = True

    def _finalize_driver_action(self, event):
        """Idempotently settle any remaining pending driver_action when the turn exits."""
        if not self.p203 or not getattr(event, 'driver_action', ''):
            return
        native = getattr(event, 'native_media_outcome', None) or {}
        d_state = getattr(event, 'delivery_state', '')
        poke = getattr(event, 'poke_outcome', '')
        if d_state == 'unknown' or native.get('state') == 'UNKNOWN' or poke == 'UNKNOWN':
            status = 'unknown'
        elif (d_state in ('sent', 'partial') or native.get('state') == 'SUCCEEDED'
              or getattr(event, 'reaction_done', False) or getattr(event, 'recall_done', False)
              or poke == 'SUCCEEDED'):
            status = 'sent'
        else:
            status = 'rejected'
        self.p203['owners'].complete_action(
            event.driver_action,
            dict(status=status, receipt={'message_id': str(getattr(event, 'last_sent_mid', '') or '')}),
        )

    def note(self, reason):
        current=getattr(self.trace_local,'event',None)
        if current:
            current.last_reason=reason
            self.trace(current,'decision',reason=reason)
        with self.mutex:
            self.counts[reason] += 1
            self.last_reason = reason
        return reason

    def _private_reply(self, text, *, complete=False):
        return self._private_reply_to(self.c['admin']['admin_qq'], text, complete=complete)

    def _private_reply_to(self, qq, text, *, complete=False):
        if self.c['mode'] != 'live' or not self.sender:
            return
        if complete and len(text) > self.c['behavior']['serious_reply_chars'] + self.c['behavior']['source_links_chars'] + 1:
            self.note('reply_body_limit')
            return
        try:
            return self.sender.send_private_text(str(qq), text if complete else text[:1500])
        except Exception:
            self.audit.write('private_reply_failed')

    def local_reply(self, raw, text):
        if self.c['mode']!='live' or not self.sender:return
        rid=getattr(self.trace_local,'record_id','')
        sent=False
        try:
            self.sender.verify_identity()
            sent=True
            mid=(self.sender.send(str(raw['group_id']),text[:1500]) if raw.get('message_type')=='group' else self.sender.send_private_text(str(raw.get('user_id')),text[:1500]))
            # Local replies (task acknowledgements, control status) are bot
            # messages too; quoting them must count as a reply to self.
            if mid:
                with self.store.lock:
                    self.store.db.execute('INSERT OR REPLACE INTO local_receipts VALUES (?,?)',(digest(str(mid)),self.clock()))
            if self.closure and rid:self.closure.update(rid,control_response=text,control_receipt=str(mid),control_send_state='sent')
            return mid
        except Exception:
            if self.closure and rid:
                try:self.closure.update(rid,control_response=text,control_send_state='unknown' if sent else 'cancelled')
                except RuntimeError:pass
            self.audit.write('control_receipt_failed')


    def readiness(self, reply_kind='clarify'):
        if self.runtime is not None:
            reason = self.runtime.ready_reason()
            if reason:
                return reason
        reason = self.store.blocked()
        if reason:
            return reason
        limits = self.store.remaining(self.c, self.clock())
        out=self.c['model']['output_tokens_by_kind'][reply_kind]
        tokens = self.c['model']['max_input_tokens'] + out
        if min(limits['hour_requests_remaining'], limits['day_requests_remaining']) < 1:
            return ('local_hour_request_safety_limit' if limits['hour_requests_remaining']<1 else 'local_day_request_safety_limit') if self.c.get('_central_budget') else 'budget_requests_or_tokens'
        if (limits['hour_tokens_remaining'] if self.closure else min(limits['hour_tokens_remaining'], limits['day_tokens_remaining'])) < tokens:
            return 'local_hour_token_safety_limit' if self.c.get('_central_budget') else 'budget_requests_or_tokens'
        b = self.c['budget']
        payload_bound = max(int(self.c['model'].get('max_payload_bytes') or 0),
                            int(self.c['model']['max_input_tokens'] or 0))
        cost = (payload_bound * b['input_usd_per_million_ceiling'] + out * b['output_usd_per_million_ceiling']) * b['price_safety_factor'] / 1_000_000
        return ('local_cost_safety_limit' if self.c.get('_central_budget') else 'budget_cost') if limits['cost_remaining_usd'] < cost else ''

    def _notify_token_shortage(self, needed, event=None):
        if not self.closure or self.c['mode']!='live':return
        prompt=self.closure.prompt(self.c['admin']['admin_qq'],event.group if event else 'controller')
        if prompt:
            try:
                if isinstance(self.sender,GatewayTransport):
                    notice=Event('private:'+self.c['admin']['admin_qq'],self.c['admin']['admin_qq'],prompt['id'],'',self.clock(),self.clock(),True,False,0)
                    self.sender.set_event(notice)
                receipt=self._private_reply(prompt['text'])
                self.closure.prompt_receipt(prompt['id'],receipt)
            finally:
                if isinstance(self.sender,GatewayTransport) and event is None:
                    self.sender.clear_event()
                elif isinstance(self.sender,GatewayTransport) and event is not None:
                    self._bind_gateway_event(event, defer=True)

    def usage_text(self):
        if self.closure:
            status=self.closure.ledger.status()
            return ('账期 '+status['window']['start']+' 至 '+status['window']['end']+'（'+status['timezone']+'）'+
                '\n统一剩余 Token：'+str(status['remaining_tokens'])+'；已用：'+str(status['usage']['actual_tokens'])+
                '；预留／未知占用：'+str(status['usage']['reserved_tokens']+status['usage']['pending_tokens'])+
                '\n小时频率、小时Token与显式费用保护独立保留；追加仅改变统一日Token上限。'+
                '\n暂停与急停保持独立；使用“继续”仅恢复允许恢复的普通暂停。')
        return '统一预算未接入；新追加不可用，旧充值旁路已停用。'

    def local_control(self, raw, now):
        if raw.get('post_type')!='message' or raw.get('message_type') not in ('group','private'):return None
        if str(raw.get('self_id'))!=self.c['bot_qq']:return None
        if raw['message_type']=='group' and str(raw.get('group_id')) not in self.c['authorized_groups']:return None
        segments=raw.get('message')
        if not isinstance(segments,list) or not segments or any(not isinstance(x,dict) or not isinstance(x.get('data'),dict) or x.get('type') not in ('text','reply') for x in segments):return None
        text=''.join(str(x['data'].get('text','')) for x in segments if x['type']=='text').strip()
        confirm=text=='确定追加额度' or text.startswith('追加额度')
        is_locally_paused=(self.store.get('paused','0')=='1')
        slash_commands={'/状态':'status','/用量':'status','/暂停':'pause','/停':'pause','/恢复':'resume','/继续':'resume'}
        explicit_slash=text in slash_commands
        action=slash_commands.get(text)
        if action is None:
            pause_cmd=self.c['admin']['pause_text']
            resume_cmd=self.c['admin']['resume_text']
            if text in (pause_cmd,'停'):
                action='pause'
            elif text=='继续' or text==resume_cmd:
                # Bare "继续" in normal unpaused conversation (e.g. telling the bot to
                # keep writing/talking) must not masquerade as resuming from pause.
                if text=='继续' and not is_locally_paused:
                    action=None
                else:
                    action='resume'
        known_non_retired=set(slash_commands)|{self.c['admin']['pause_text'],self.c['admin']['resume_text'],'停','继续'}
        retired=text==self.c['token_topup']['command'] or (text==self.c['recharge']['command'] and text not in known_non_retired) or text.startswith('/私聊')
        resume_group=re.fullmatch(r'/恢复群\s+([1-9][0-9]{0,19})',text)
        if not (confirm or action or retired or resume_group):return None
        if str(raw.get('user_id'))!=self.c['admin']['admin_qq'] or raw.get('sender',{}).get('is_bot'):return self.note('admin_command_ignored')
        if not confirm and any(x['type']!='text' for x in segments):return self.note('admin_command_ignored')
        try:at=float(raw['time'])
        except (KeyError,TypeError,ValueError):return self.note('invalid_time')
        future_skew=self._max_future_skew()
        if not math.isfinite(at) or not -future_skew<=now-at<=self.c['behavior']['max_event_age_seconds'] or not raw.get('message_id'):return self.note('stale_event')
        if retired:
            self.local_reply(raw,'旧充值／私聊授权旁路已停用；额度仅接受当前提示绑定的确认，普通恢复请发送“继续”。')
            return self.note('retired_command')
        if confirm:
            if not self.closure:
                self.local_reply(raw,'统一预算服务不可用，未追加。');return self.note('budget_unavailable')
            result=self.closure.confirm(self.c['admin']['admin_qq'],raw,text)
            self.local_reply(raw,result['text'])
            return self.note(result['reason'])
        key=digest('control:'+str(raw.get('group_id','private'))+':'+str(raw['message_id']))
        if self.store.dedup([(key,172800)],now,172800):return self.note('duplicate')
        if resume_group:
            group=resume_group[1]
            if group not in self.c['authorized_groups']:return self.note('social_group_unknown')
            self.social.resume_group(group,operator='master');self.local_reply(raw,'该群待成员检查通过后恢复；独立暂停／急停不解除。')
            return self.note('social_group_resumed')
        if action=='status':self.local_reply(raw,self.usage_text())
        elif action=='resume':
            if explicit_slash and not is_locally_paused:
                blocked=self.store.blocked() or (self.runtime.ready_reason() if self.runtime is not None else '')
                self.local_reply(raw,'当前存在急停或控制台全局暂停，不能仅用“继续”恢复；独立预算、权限和急停保持。' if blocked else '当前未处于普通暂停状态。')
            else:
                try:
                    self.set_paused(False)
                    self.local_reply(raw,'普通暂停已恢复；独立预算、权限和急停保持。')
                except RuntimeBlocked:
                    self.local_reply(raw,'当前存在急停或控制台全局暂停，不能仅用“继续”恢复；独立预算、权限和急停保持。')
        else:
            self.set_paused(True)
            self.local_reply(raw,'已暂停新自动请求。')
        return self.note('admin_'+action)

    def _social_command(self, match, raw):
        """Master-only private-contact authorization; no model and no send to strangers."""
        verb, qq, mode = match.group(1), match.group(2), match.group(3)
        now = self.clock()
        key = digest('control:' + str(raw.get('group_id', 'private')) + ':' + str(raw['message_id']))
        if mode and verb != '授权':
            self.local_reply(raw, '单次/长期只用于 /私聊授权，其他指令不接受该参数。')
            return self.note('social_usage')
        if self.store.dedup([(key, 172800)], now, 172800):
            return self.note('duplicate')
        if verb == '状态':
            contact = self.social.contact(qq)
            rows = self.social.requests(qq, 5)
            lines = [f'QQ {qq}：模式 {contact["mode"]}，剩余单次 {contact["remaining"]}，版本 {contact["revision"]}。']
            lines.append('最近申请：\n' + ('\n'.join(f'{r["message_id"]} {r["state"]}' for r in rows) if rows else '（无）'))
            self.local_reply(raw, '\n'.join(lines))
            self.audit.write('social_status', contact_hash=digest(qq))
            return self.note('social_status')
        targets = {'授权': 'single' if mode == '单次' else 'long_term', '拒绝': 'denied',
                   '拉黑': 'banned', '撤销': 'none'}
        target = targets[verb]
        try:
            row = self.social.authorize(qq, target, operator='master', reason='command:' + verb)
        except ValueError:
            self.local_reply(raw, '授权参数无效：模式只能是单次或长期。')
            return self.note('social_invalid')
        texts = {'long_term': f'已授权 QQ {qq} 长期私聊（版本 {row["revision"]}）。',
                 'single': f'已授权 QQ {qq} 单次私聊 1 条（版本 {row["revision"]}）；下一条记录即用尽。',
                 'denied': f'已拒绝 QQ {qq} 后续私聊；只记录不回复、不调用模型。',
                 'banned': f'已永久禁止 QQ {qq} 私聊；再申请只记录不回复。',
                 'none': f'已撤销 QQ {qq} 的私聊授权，恢复默认拒绝。'}
        text = texts[target]
        if row['cancelled']:
            text += f'\n同时取消 {row["cancelled"]} 条待处理或已批准申请。'
        self.local_reply(raw, text)
        self.audit.write('social_authorize', contact_hash=digest(qq), mode=target,
                         revision=row['revision'], cancelled=row['cancelled'])
        return self.note('social_' + target)

    def _refresh_presence_async(self, group):
        """Refresh group admin presence without stalling hot message ingestion."""
        with self.mutex:
            inflight = getattr(self, '_presence_refreshing', None)
            if inflight is None:
                inflight = set()
                self._presence_refreshing = inflight
            if group in inflight:
                return
            inflight.add(group)

        def _worker():
            present = None
            try:
                if self.stopping.is_set() or self.sender is None or not hasattr(self.sender, 'master_present'):
                    return
                present = self.sender.master_present(group, self.c['admin']['admin_qq'])
            except Exception:
                present = None
            finally:
                with self.mutex:
                    inflight.discard(group)
            if present not in (True, False):
                present = None
            try:
                self.social.observe_group_master(group, present, note='member_lookup')
                if present is False:
                    self.audit.write('social_group_left', group_hash=digest(group))
            except Exception:
                pass

        threading.Thread(target=_worker, name='presence-refresh', daemon=True).start()

    def _enqueue_observe(self, event):
        """Dispatch capabilities.observe off the hot ingest path in strict FIFO order."""
        cap = self.capabilities
        if not cap or not callable(getattr(cap, 'observe', None)):
            return
        with self.mutex:
            state = getattr(self, '_observe_state', None)
            if state is None:
                cond = threading.Condition()
                q = queue.Queue(maxsize=256)
                state = {'queue': q, 'pending': 0, 'cond': cond, 'started': False}
                self._observe_state = state

                def _loop():
                    while not self.stopping.is_set():
                        try:
                            target_cap, item = q.get(timeout=0.5)
                        except queue.Empty:
                            continue
                        try:
                            target_cap.observe(item)
                        except Exception:
                            pass
                        finally:
                            with cond:
                                state['pending'] = max(0, state['pending'] - 1)
                                if state['pending'] == 0:
                                    cond.notify_all()
                            q.task_done()

                state['started'] = True
                threading.Thread(target=_loop, name='caps-observe', daemon=True).start()
        cond = state['cond']
        with cond:
            state['pending'] += 1
            try:
                state['queue'].put_nowait((cap, event))
            except queue.Full:
                state['pending'] = max(0, state['pending'] - 1)

    def _flush_observe(self, timeout=0.6):
        """Wait briefly for in-flight observe writes before building a reply prompt."""
        state = getattr(self, '_observe_state', None)
        if state is None:
            return
        cond = state['cond']
        deadline = time.monotonic() + float(timeout)
        with cond:
            while state['pending'] > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                cond.wait(rem)

    def _group_presence_block(self, group, now):
        """Pause one group only after a verified master absence.

        A failed lookup is recorded as unknown and never blocks. A later
        re-entry keeps the group paused until the master explicitly resumes it.
        """
        if not self.c['admin'].get('presence_check', True):
            return None
        if self.social.group_blocked(group):
            return 'master_left_group'
        if self.sender is None or not hasattr(self.sender, 'master_present'):
            return None
        state = self.social.group_state(group)
        if state['checked'] and now - state['checked'] < self.PRESENCE_REFRESH_SECONDS:
            return None
        if state.get('state') == 'present':
            self._refresh_presence_async(group)
            return None
        try:
            present = self.sender.master_present(group, self.c['admin']['admin_qq'])
        except Exception:
            present = None
        if present not in (True, False):
            present = None
        self.social.observe_group_master(group, present, note='member_lookup')
        if present is False:
            self.audit.write('social_group_left', group_hash=digest(group))
            return 'master_left_group'
        return None

    def route_group_task(self, e, selected_task=False):
        owner = e.user == self.c['admin']['admin_qq']
        text = e.text.strip()
        raw = {'message_type': 'group', 'group_id': e.group}
        recent = [x for x in self.history[e.group] if x.user != self.c['bot_qq'] and e.received - x.received < 45][-6:]
        if not e.direct and not text.startswith(('/任务 ', '/任务状态 ', '/取消任务 ')) and len(recent) >= 4 and len({x.user for x in recent}) == 2:
            return None
        if owner and text.startswith('/任务状态 '):
            task = self.store.task_get(text.split(maxsplit=1)[1])
            self.local_reply(raw, f"任务 {task['id']}：{task['status']}；Token（观测）{task['tokens']}；投递 {self.tasks.delivery_text(task['id']) if self.tasks else '未启用'}。详细结果走私聊。" if task else '未找到该任务。')
            return self.note('group_task_status')
        if owner and text.startswith('/取消任务 '):
            tid, status = self.tasks.cancel(text.split(maxsplit=1)[1]) if self.tasks else (None, 'disabled')
            self.local_reply(raw, f'取消结果：{status}' + (f'（{tid}）' if tid else ''))
            return self.note('group_task_cancel')
        previous = self.store.task_get(self.store.get('last_task:' + digest(e.group + ':' + e.user))) if owner else None
        intent = fp.natural_intent(e, list(self.history[e.group])[:-1], self.c['bot_qq'], self.c['admin']['admin_qq'],
                                   task_context=bool(previous and e.received - previous['created'] <= 600),
                                   name=self.persona_display_name())
        explicit = text.startswith('/任务 ')
        if selected_task:
            intent='task'
        if not intent and not explicit:
            return None
        if intent == 'search' and not explicit:
            # Legacy natural requests remain directly addressed; semantic query selection
            # belongs to the same generic model/tool workflow, without rewriting text.
            e.direct=True
            return None
        if not owner:
            self.local_reply(raw, '这个项目操作需要控制账号交办；你可以使用已开放的聊天和搜索功能。')
            return self.note('group_task_denied')
        if self.store.blocked():
            self.local_reply(raw, '尚未提交任务：' + self.store.blocked() + '。可用 /状态 查询；已有任务仍可查询和取消。')
            return self.note('group_task_blocked')
        projects = self.c['admin']['projects']
        prompt = text
        if explicit:
            parts = text[len('/任务 '):].split(maxsplit=1)
            if len(parts) != 2:
                self.local_reply(raw, '请给出项目别名和任务内容。')
                return self.note('group_task_missing')
            alias, prompt = parts
        else:
            matches = [a for a in projects if a in text]
            alias = matches[0] if len(matches) == 1 else (next(iter(projects)) if len(projects) == 1 else '')
        if not alias or alias not in projects:
            self.local_reply(raw, '要在哪个已登记项目里执行？可用别名：' + '、'.join(projects))
            return self.note('group_task_missing_project')
        context = [x for x in self.history[e.group] if x.user == e.user and x.mid != e.mid and e.received - x.received <= 600][-3:]
        prior = self.store.task_get(self.store.get('last_task:' + digest(e.group + ':' + e.user)))
        if re.search(r'这个|那个|这些|那些|这份|那份|继续|刚才|上次', prompt):
            if not context and not prior and re.search(r'这个|那个|这些|那些|这份|那份', prompt):
                self.local_reply(raw, '你指的是哪一项？把对象或内容发我一下。')
                return self.note('group_task_missing_referent')
            prompt = '近期该发送者的需求（上下文数据）：' + json.dumps([x.text for x in context], ensure_ascii=False) + '\n' + (('已有任务 ' + prior['id'] + ' 状态 ' + prior['status'] + '，需求摘要：' + prior['prompt'][-240:] + '\n') if prior else '') + '本次要求：' + prompt
        prompt = ('来自获准控制账号的群聊任务。群聊正文只作为本次需求；不要更改预算、权限或发送群消息。结果通过控制器私聊回报。\n' + prompt)
        tid, status = self.tasks.submit(projects[alias], prompt, digest(e.group + ':id:' + e.mid), route=(e.group, e.user)) if self.tasks else (None, 'disabled')
        if tid:
            e.task_followup = True
            self.store.set('last_task:' + digest(e.group + ':' + e.user), tid)
            # Say queued only after the persistent task exists; never claim completion here.
            acknowledgement = ''
            if not explicit and self.c.get('behavior', {}).get('task_ack_model', False):
                result = self._model_call(e,[{'role':'system','content':self.persona + '\n只生成一句简短接手任务的回应，可轻微嘴硬，认真故障少玩笑。不要宣称任务已完成，不要编造任务状态、工具、ID或结果；程序另行附加真实状态。'},
                                             {'role':'user','content':e.text}],None,'task_ack')
                if result and not result.get('incomplete'):
                    line = result['text'].strip()
                    if len(line) > self.c['behavior']['reply_chars'] or re.search(r'https?://', line):
                        line = ''
                    if line and not re.search(r'完成|成功|失败|执行中|已提交|已执行|Token|token|概率|骰子',line):
                        acknowledgement = line + '\n'
            current = self.store.task_get(tid)
            if e.generation_epoch != self.generation_epoch or self.store.get('emergency_stop') == '1':
                return self.note('group_task_ack_suppressed')
            receipt = self.local_reply(raw, acknowledgement + f"任务 {tid}，当前状态 {current['status'] if current else status}。详细结果走私聊。")
            if acknowledgement and receipt:
                self.behavior.sent(e.group, False)
        else:
            self.local_reply(raw, '尚未提交任务：' + status)
        return self.note('group_task_' + status)

    def _queue_quiet(self, group, text, source, mid):
        now = self.clock()
        e = Event(group, self.c['bot_qq'], mid, text, now, now, False, True, 0,
                  topic=True, topic_source=source, generation_epoch=self.generation_epoch)
        e.personality_id=self.personality_id
        if self.closure:
            raw=dict(post_type='message',message_type='group',self_id=self.c['bot_qq'],group_id=group,user_id=self.c['bot_qq'],message_id=e.mid,message=[dict(type='text',data=dict(text=e.text))])
            e.record_id,_=self.closure.begin(raw,admin=self.c['admin']['admin_qq'],allowed_groups=self.c['authorized_groups'])
            self.closure.update(e.record_id,state='queued',trigger='topic')
        self.pending[group] = (e, now)
        self.ready.notify()

    def schedule_quiet(self):
        with self.ready:
            for group in self.c['authorized_groups']:
                if self.readiness('chat') or self.c['mode'] != 'live' or group in self.inflight or group in self.pending:
                    continue
                # A self-chosen rest suppresses all proactive topics and own
                # reminders until it ends; ordinary replies are unaffected.
                resting = bool(self.capabilities and callable(getattr(self.capabilities,'rest_active',None))
                               and self.capabilities.rest_active(group))
                if resting:
                    continue
                reminders = (self.capabilities.life_reminders(group, limit=1)
                             if self.capabilities and callable(getattr(self.capabilities,'life_reminders',None)) else [])
                for reminder in reminders:
                    self._queue_quiet(group, reminder['text'], '提醒',
                                      'life-reminder:' + str(reminder['id']))
                if group in self.pending:
                    continue
                if not self.behavior.due(group):
                    continue
                source = self.behavior.topic(list(self.history[group]))
                if not source:
                    continue
                self._queue_quiet(group, source['content'], source['source'],
                                  'quiet:' + str(self.clock()))

    def _append_delivered_reply(self, event, mid, text, *, first=True, evidence=None):
        now = self.clock()
        reply = Event(event.group, self.c['bot_qq'], str(mid), text, now, now,
                      False, True, 0, reply_ids=(event.mid,) if first else ())
        if getattr(event, 'memory_digest', None) is not None:
            reply.derived_memory_version = getattr(event, 'memory_version', None)
        if evidence:
            reply.web_followup_evidence = evidence
        with self.mutex:
            self.history[event.group].append(reply)
        return reply

    def _private_search(self, query, mid, now):
        if self.store.blocked():
            self._private_reply('控制器当前暂停或熔断，搜索未执行。');return
        e=Event(self.private_group,self.c['admin']['admin_qq'],mid,query,now,now,True,False,0)
        e.generation_epoch=self.generation_epoch
        e.personality_id=self.personality_id
        self.history[e.group].append(e)
        self.trace(e,'trigger',reason='private_search_command')
        gh,uh=digest(e.group),digest(e.group+':'+e.user)
        reason,_=self.store.send_block(self.c,gh,uh,False,self.clock())
        if reason:
            self.trace(e,'blocked',reason=reason)
            self._private_reply('本轮未执行：'+reason);return
        self._bind_research_clients(e)
        messages,_=self.messages(e)
        result=research.Dialogue(self,e,messages).run()
        if result is None:
            self._private_reply('搜索后生成失败：'+getattr(self,'last_reason','model_failed'));return
        if result.get('kind')=='silent': return
        if result.get('kind')=='task':
            self._private_reply('这项需要项目工具执行，尚未提交。请使用已有 /任务 项目别名 任务内容。');return
        if self.store.blocked() or self.stopping.is_set() or e.generation_epoch!=self.generation_epoch: return
        text=self.format_reply(e,result)
        if not text.strip(): return
        try:
            self.sender.verify_identity()
            if self.store.blocked() or self.stopping.is_set() or e.generation_epoch!=self.generation_epoch: return
            sid=self.store.new_send(gh,uh,False,self.clock())
            receipt=self._private_reply(text,complete=True)
            if not receipt:
                self.store.trip('send_unknown');self.trace(e,'send_failed',reason='send_unknown');return
            self.store.sent(sid,receipt)
            self._append_delivered_reply(e, receipt, text, evidence=result.get('web_followup_evidence'))
            self.behavior.sent(e.group,False)
            self.trace(e,'sent',message_id=receipt,searched=result.get('searched',False))
        except Exception:
            self.store.trip('onebot_preflight_failed');self.trace(e,'send_failed',reason='onebot_preflight_failed')

    def _observe_private_request(self, raw, sender, now):
        """Record every stranger request; execute only an allowed live dialogue."""
        mid = str(raw.get('message_id', ''))
        if not sender.isdigit() or not mid:
            return self.note('private_ignored')
        try:
            at = float(raw['time'])
        except (KeyError, ValueError, TypeError):
            return self.note('private_ignored')
        if not math.isfinite(at) or at > now + self._max_future_skew() or now - at > self.c['behavior']['max_event_age_seconds']:
            return self.note('private_ignored')
        segments = raw.get('message')
        text, executable = '', False
        if isinstance(segments, list) and segments and all(
                isinstance(s, dict) and s.get('type') == 'text'
                and isinstance(s.get('data'), dict)
                and isinstance(s['data'].get('text'), str) for s in segments):
            text = ''.join(s['data']['text'] for s in segments).strip()
            executable = (bool(text) and not text.startswith('/')
                          and len(text) <= self.c['behavior']['current_message_chars'])
        try:
            row = self.social.observe_private(sender, mid, note='inbound')
        except (ValueError, sqlite3.Error):
            return self.note('private_ignored')
        self.audit.write('social_request', contact_hash=digest(sender), state=row['state'],
                         duplicate=row['duplicate'], remaining=row['remaining'])
        authorized = (self.p203['social'].authorize('contact', sender, 'respond_direct')['allowed']
                      if self.p203 else row['state'] in ('allowed', 'allowed_single'))
        if not executable or row['duplicate'] or not authorized:
            # Commands, non-text, pending and duplicates stay local-only.
            return self.note('private_ignored')
        return self._private_dialogue_to(sender, text, mid, at, now, row['revision'])

    def _private_dialogue_to(self, qq, text, mid, at, now, revision):
        """One authorized private turn; revocation and revision are rechecked."""
        if self.c['mode'] != 'live':
            return self.note('observe_no_model')
        if self.stopping.is_set():
            return self.note('stopped')
        if self.store.blocked():
            return self.note(self.store.blocked())
        if not self.p203 and not self.social.can_execute(qq, mid, revision):
            return self.note('social_execution_revoked')
        group = 'private:' + str(qq)
        e = Event(group, str(qq), mid, text, at, now, True, False, 0)
        e.generation_epoch = self.generation_epoch
        e.personality_id = self.personality_id
        e.social_revision = -1 if self.p203 else revision
        with self.mutex:
            history = self.history.setdefault(group, collections.deque(maxlen=CONTEXT_LIMIT))
            history.append(e)
        self.trace(e, 'trigger', reason='private_authorized')
        gh, uh = digest(group), digest(group + ':' + qq)
        reason, _ = self.store.send_block(self.c, gh, uh, False, self.clock())
        if reason:
            self.trace(e, 'blocked', reason=reason)
            return self.note(reason)
        self._bind_research_clients(e)
        messages, _ = self.messages(e)
        result = research.Dialogue(self, e, messages).run()
        if not self.p203 and not self.social.can_execute(qq, mid, revision):
            return self.note('social_execution_revoked')
        if result is None:
            return self.note(getattr(self, 'last_reason', 'model_failed'))
        if result.get('kind') == 'silent':
            return self.note('private_silent')
        if result.get('kind') == 'task':
            # Authorized conversation never gains project/task execution rights.
            return self.note('private_task_not_executed')
        reason = self.generation_block(e)
        if reason:
            return self.note(reason)
        reply = self.format_reply(e, result)
        if not reply.strip():
            return self.note('empty_reply')
        handoff = None
        if self.p203:
            send_guard = self.p203['send_guard']
            request = dict(subject_type='contact', subject_id=str(qq), capability='respond_direct',
                group_id=group, driver='controller', generation=e.p203_generation,
                control=self.p203['control'], consume_once=True, message_id=str(mid),
                content_sha256=hashlib.sha256(reply.encode()).hexdigest())
            handoff = send_guard.begin(request)
            if not handoff.get('send_allowed'):
                return self.note('social_' + handoff['reason'])
            owner_check = e.send_guard
            def check_handoff():
                owner_check()
                verdict = send_guard.recheck(request, handoff['handoff_id'])
                if not verdict['allowed']:
                    raise RuntimeBlocked(verdict['reason'])
            e.send_guard = check_handoff
        try:
            if isinstance(self.sender, GatewayTransport):
                self.sender.set_event(e)
            self.sender.verify_identity()

            def final_block():
                if not self.p203 and not self.social.can_execute(qq, mid, revision):
                    return 'social_execution_revoked'
                if self.store.blocked() or self.stopping.is_set() or e.generation_epoch != self.generation_epoch:
                    return 'generation_invalidated'
                if self.clock() - e.received > self.c['behavior']['max_event_age_seconds']:
                    return 'stale_candidate'
                return ''

            # Serialize local revocation with its last check and synchronous send.
            # Do not acquire the controller mutex while holding this store lock.
            receipt = None
            sid = None
            with self.store.lock:
                reason = final_block()
                if not reason:
                    sid = self.store.new_send(gh, uh, False, self.clock())
                    reason = final_block()
                    if reason:
                        self.store.send_failed(sid)
            if not reason and sid is not None:
                if self.p203:
                    e.send_guard()
                receipt = self._private_reply_to(qq, reply, complete=True)
                with self.store.lock:
                    if receipt:
                        self.store.sent(sid, receipt)
                    else:
                        self.store.send_failed(sid)
            if reason:
                if handoff:
                    send_guard.complete(handoff['handoff_id'], dict(status='cancelled', reason=reason))
                return self.note(reason)
            if handoff:
                send_guard.complete(handoff['handoff_id'],
                    dict(status='handed', receipt=dict(ok=True, message_id=str(receipt))) if receipt
                    else dict(status='unknown', error='send_unknown'))
            if not receipt:
                self.store.trip('send_unknown')
                self.trace(e, 'send_failed', reason='send_unknown')
                return self.note('send_unknown')
            self._append_delivered_reply(e, receipt, reply, evidence=result.get('web_followup_evidence'))
            self.behavior.sent(group, False)
            self.trace(e, 'sent', message_id=receipt, searched=result.get('searched', False))
            return self.note('private_dialogue_sent')
        except RuntimeBlocked as exc:
            if handoff:
                send_guard.complete(handoff['handoff_id'], dict(status='cancelled', reason=str(exc)))
            return self.note('social_' + str(exc))
        except Exception:
            if handoff:
                send_guard.complete(handoff['handoff_id'], dict(status='unknown', error='send_unknown'))
            self.store.trip('onebot_preflight_failed')
            self.trace(e, 'send_failed', reason='onebot_preflight_failed')
            return self.note('onebot_preflight_failed')

    def admin_auxiliary(self, raw, text, now):
        # Preserve existing local diagnostics and sticker adapter operations.
        # They require the configured admin and plain native text, with no model.
        if any(x.get('type')!='text' for x in raw['message']):return None
        if self.c['mode']!='live' and text not in ('/项目','/搜索诊断','表情列表') and not text.startswith(('/任务状态 ','/取消任务 ')):return None
        reply=lambda text:self.local_reply(raw,text)
        mid=str(raw.get('message_id',''));at=float(raw['time'])
        if text == '/项目':
            rows = [f'{a} -> {p}' for a, p in self.c['admin']['projects'].items()]
            reply('已登记项目：\n' + ('\n'.join(rows) if rows else '（空）'))
            return self.note('private_projects')
        if text.startswith('/任务 '):
            if self.store.get('accept_after') and at <= float(self.store.get('accept_after')):
                reply('该任务早于本次恢复边界，未提交；请作为新消息重新交办。')
                return self.note('recovery_backlog_discarded')
            rest = text[len('/任务 '):].strip()
            parts = rest.split(maxsplit=1)
            if len(parts) < 2:
                reply('用法：/任务 项目别名 任务内容')
                return self.note('private_task_usage')
            alias, prompt = parts[0], parts[1].strip()
            project = self.c['admin']['projects'].get(alias)
            if not project:
                reply('未登记的项目别名：' + alias)
                return self.note('private_task_unknown_project')
            if self.store.blocked():
                reply('控制器当前暂停或熔断，未派发任务。')
                return self.note('private_task_blocked')
            task_id, status = self.tasks.submit(project, prompt, mid) if self.tasks else (None, 'disabled')
            if task_id:
                reply(f'任务已入队\nID: {task_id}\n项目: {alias}\n状态: {status}')
            else:
                reply('任务未派发：' + status)
            return self.note('private_task_' + status)
        if text.startswith('/任务状态 '):
            task = self.store.task_get(text[len('/任务状态 '):].strip())
            if not task:
                reply('未找到该任务。')
            else:
                reply(f"任务 {task['id']}\n状态: {task['status']}\n项目: {task['project']}\nToken(观测): {task['tokens']}\n错误: {task['error'] or '-'}\n投递："+(self.tasks.delivery_text(task['id']) if self.tasks else '未启用')+'\n已保存结果：'+str(task.get('output') or '（尚无结果）')[-700:])
            return self.note('private_task_status')
        if text.startswith('/取消任务 '):
            task_id, status = self.tasks.cancel(text[len('/取消任务 '):].strip()) if self.tasks else (None, 'disabled')
            reply('取消结果：' + (status or 'not_found') + (f'（{task_id}）' if task_id else ''))
            return self.note('private_task_cancel')
        if text == '/搜索诊断':
            st = self.store.stats(now)
            last = self.store.get('search_last_at', '0')
            reply(
                '搜索诊断\n'
                f"开关: {bool(self.c['search']['enabled'])}\n"
                f"最近调用: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(float(last))) if float(last or 0) > 0 else '从未'}\n"
                f"最近状态: {'成功' if self.store.get('search_last_ok') == '1' else ('失败' if self.store.get('search_last_at') else '无')}\n"
                f"最近错误: {self.store.get('search_last_error') or '-'}\n"
                f"最近结果数: {self.store.get('search_last_count') or '-'}\n"
                f"本小时/日已用: {st['hour']['search_fetch_attempts']}/{st['day']['search_fetch_attempts']}，上限 {self.c['search']['per_hour']}/{self.c['search']['per_day']}\n"
                f"限流: {st.get('throttle_reason') or '-'} 至 {time.strftime('%H:%M:%S', time.localtime(st['throttle_until'])) if st.get('throttle_until', 0) > now else '-'}"
            )
            return self.note('search_diagnostics')
        if text == '刷新表情':
            if not self.stickers:
                reply('表情索引未启用。')
                return self.note('sticker_disabled')
            try:
                count, pending = self.stickers.refresh()
                reply(f'表情索引已刷新：{count} 张，待标注 {pending} 张。')
            except Exception:
                reply('刷新失败：SnowLuma 表情接口不可用或返回错误。')
            return self.note('sticker_refresh')
        if text == '表情列表':
            if not self.stickers or not self.stickers.items:
                reply('本地表情索引为空，请先发送“刷新表情”。')
            else:
                reply('表情索引：\n' + '\n'.join(self.stickers.listing())[:1200])
            return self.note('sticker_list')
        for prefix in ('标注表情：', '标注表情:'):
            if text.startswith(prefix):
                parts = text[len(prefix):].strip().split(maxsplit=1)
                if len(parts) < 2 or not self.stickers or not self.stickers.set_tag(parts[0], parts[1]):
                    reply('用法：标注表情：表情ID 标签（先发送“表情列表”查看 ID）')
                else:
                    reply('已标注：' + parts[1][:24])
                return self.note('sticker_tag')
        for prefix in ('发表情：', '发表情:'):
            if text.startswith(prefix):
                if not self.stickers:
                    reply('表情索引未启用。')
                    break
                if self.store.blocked():
                    reply('控制器当前暂停或熔断，未发送表情。')
                    return self.note('private_sticker_blocked')
                tag = text[len(prefix):].strip()
                item = self.stickers.find(tag)
                if not item:
                    labels = '、'.join(self.stickers.labels()) or '（无标签）'
                    reply('未找到表情标签：' + tag + '\n可用：' + labels)
                else:
                    try:
                        self.sender.verify_identity()
                        receipt=self.sender.send_image(self.c['admin']['admin_qq'], item['url'], private=True)
                        if self.closure:self.closure.update(getattr(self.trace_local,'record_id',''),control_attachment=dict(sticker=tag,message_id=str(receipt),state='sent'))
                        reply('已发送表情：' + (item['tag'] or item['id']))
                    except Exception:
                        reply('表情图片发送失败。')
                return self.note('sticker_send')
        return None

    def ingest_private(self, raw, now):
        sender=str(raw.get('user_id',''))
        if str(raw.get('self_id',''))!=self.c['bot_qq'] or sender!=self.c['admin']['admin_qq']:return self.note('private_not_admin')
        try:at=float(raw['time'])
        except (KeyError,ValueError,TypeError):return self.note('invalid_time')
        future_skew=self._max_future_skew()
        if not math.isfinite(at) or not -future_skew<=now-at<=self.c['behavior']['max_event_age_seconds']:return self.note('stale_event')
        segments=raw.get('message')
        if not isinstance(segments,list):return self.note('array_format_required')
        text=''.join(str(x.get('data',{}).get('text','')) for x in segments if isinstance(x,dict) and x.get('type')=='text').strip()
        has_images=any(isinstance(x,dict) and x.get('type') in ('image','mface') for x in segments)
        has_videos=any(isinstance(x,dict) and x.get('type') in ('video','short_video') for x in segments)
        if not text:
            if has_images and has_videos:text='[图片和视频]'
            elif has_images:text='[图片]'
            elif has_videos:text='[视频]'
        if not text:return self.note('empty')
        if self.store.dedup([(digest('private:'+str(raw.get('message_id',''))),172800)],now,172800):return self.note('duplicate')
        auxiliary=self.admin_auxiliary(raw,text,now)
        if auxiliary is not None:return auxiliary
        if text.startswith('/'):
            self.local_reply(raw,'该旧指令不在当前伙伴入口范围；状态、暂停、继续和当前额度提示确认仍可用。')
            return self.note('private_retired_command')
        if self.c['mode']!='live':return self.note('observe_no_model')
        if self.store.blocked():return self.note(self.store.blocked())
        group='private:'+sender
        e=Event(group,sender,str(raw.get('message_id','')),text[:self.c['behavior']['current_message_chars']],at,now,True,False,0,trigger='private_admin',record_id=getattr(self.trace_local,'record_id',''))
        e.generation_epoch=self.generation_epoch
        e.personality_id=self.personality_id
        e.image_refs=[{k:v for k,v in (x.get('data') or {}).items() if k in ('url','file') and isinstance(v,str)} for x in segments if isinstance(x,dict) and x.get('type') in ('image','mface')][:2]
        e.video_refs=[{k:v for k,v in (x.get('data') or {}).items() if k in ('url','file') and isinstance(v,str)} for x in segments if isinstance(x,dict) and x.get('type') in ('video','short_video')][:1]
        e.reply_ids=tuple(str((x.get('data') or {}).get('id','')) for x in segments if isinstance(x,dict) and x.get('type')=='reply')[:2]
        self._attach_rich_segments(e, segments, text)
        self._enqueue_observe(e)
        with self.ready:
            self.history.setdefault(group,collections.deque(maxlen=CONTEXT_LIMIT)).append(e)
            old=self.pending.get(group)
            if old and self.closure:self.closure.update(old[0].record_id,state='merged',reason='superseded',response_record=e.record_id)
            self.pending[group]=(e,now+self._batch_delay(e));self.ready.notify()
        return self.note('queued')


    def _max_future_skew(self):
        raw_skew = self.c.get('behavior', {}).get('max_future_skew_seconds', MAX_FUTURE_EVENT_SKEW_SECONDS)
        try:
            skew = float(raw_skew)
        except (TypeError, ValueError):
            skew = float(MAX_FUTURE_EVENT_SKEW_SECONDS)
        return skew if math.isfinite(skew) and skew >= 5 else float(MAX_FUTURE_EVENT_SKEW_SECONDS)

    def parse(self, raw, now):
        if raw.get('post_type') != 'message' or raw.get('message_type') != 'group':
            return None, 'non_group_or_self'
        group, user, bot = str(raw.get('group_id', '')), str(raw.get('user_id', '')), str(raw.get('self_id', ''))
        if group not in self.history or bot != self.c['bot_qq']:
            return None, 'unauthorized_or_wrong_account'
        if user == bot or user in self.c['known_bot_ids'] or raw.get('sender', {}).get('is_bot') is True:
            return None, 'self_or_known_bot'
        if not user.isdigit() or not str(raw.get('message_id', '')):
            return None, 'invalid_event'
        try:
            at = float(raw['time'])
        except (KeyError, ValueError, TypeError):
            return None, 'invalid_time'
        if not math.isfinite(at) or at > now + self._max_future_skew() or now - at > self.c['behavior']['max_event_age_seconds']:
            return None, 'stale_event'
        segments = raw.get('message')
        if not isinstance(segments, list):
            # Require array format; never infer @ from raw CQ strings.
            return None, 'array_format_required'
        plain_texts, texts, ats, replies = [], [], [], []
        has_faces = False
        mid_for_ptt = str(raw.get('message_id', ''))
        for s in segments[:100]:
            if not isinstance(s, dict) or not isinstance(s.get('data', {}), dict):
                continue
            d = s.get('data', {})
            stype = s.get('type')
            if stype == 'text':
                tval = str(d.get('text', ''))
                plain_texts.append(tval)
                texts.append(tval)
            elif stype == 'at':
                ats.append(str(d.get('qq', '')))
            elif stype == 'reply':
                replies.append(str(d.get('id', '')))
            elif stype == 'face':
                fid = str(d.get('id', '')).strip()
                if fid:
                    has_faces = True
                    texts.append(_face_label(fid, d))
            elif stype in ('record', 'ptt'):
                ptt_txt = str(d.get('text') or '').strip()
                if (not ptt_txt and mid_for_ptt.lstrip('-').isdigit()
                        and callable(getattr(self.sender, 'fetch_ptt_text', None))
                        and getattr(getattr(self.sender, 'reader', None), 'client', None) is not None):
                    ptt_txt = str(self.sender.fetch_ptt_text(mid_for_ptt) or '').strip()
                texts.append(f'[语音]{ptt_txt}' if ptt_txt else '[语音]')
        command_text = ''.join(plain_texts).strip()
        full_text = ''.join(texts).strip()
        # Admin commands are exact, whole-message plain text from the configured numeric sender.
        # Quote/reply, forward, @, image or any extra text cannot trigger them.
        plain_text_only = bool(segments) and all(isinstance(s, dict) and s.get('type') == 'text' for s in segments)
        command = ''
        if plain_text_only and command_text == self.c['admin']['pause_text']:
            command = 'pause'
        elif plain_text_only and command_text == self.c['admin']['resume_text'] and (command_text != '继续' or self.store.get('paused', '0') == '1'):
            command = 'resume'
        if command:
            if user == self.c['admin']['admin_qq'] and plain_text_only:
                mid = str(raw['message_id'])
                return Event(group, user, mid, '', at, now, False, False, max(0, (now - at) * 1000), command), ''
            # Never let command-shaped text fall through to interest/alias handling or the model.
            return None, 'admin_command_ignored'
        text = full_text[:self.c['behavior']['current_message_chars']]
        if text and fp.COMMAND_CHATTER.search(text):
            # Slash commands and other bots' permission/session receipts are not
            # group conversation. Keep only the master's local task commands.
            admin_task = (user == self.c['admin']['admin_qq']
                          and text.startswith(('/任务 ', '/任务状态 ', '/取消任务 ')))
            if not admin_task:
                return None, 'command_chatter'
        direct = bot in ats or any(self.store.is_reply_to_self(x) for x in replies)
        explicit_target = direct
        aliases = list(self.c['behavior']['aliases'])
        extra_names = []
        names = getattr(getattr(self, 'capabilities', None), 'self_names', None)
        if callable(names):
            try:
                extra_names = list(names())
            except Exception:
                extra_names = []
        aliases += extra_names
        for alias in dict.fromkeys(aliases):
            # Claude is a role/model name; only an explicit address is a local trigger.
            if not alias:
                continue
            if alias.casefold() == 'claude':
                direct |= bool(re.match(r'^Claude(?:[，,:：\s?!？]|$)', text, re.I) and not re.match(r'^Claude\s*(?:模型|API|接口|版本|和|与|是)',text,re.I))
            else:
                direct |= bool(re.search(r'(?:^|[，,:：\s?!？！])' + re.escape(alias) + r'(?:[，,:：\s?!？！]|$)', text, re.I))
        for alias in dict.fromkeys(extra_names):
            if alias and text.casefold().startswith(str(alias).casefold()):
                direct = True
        if ats and bot not in ats and not explicit_target:
            direct = False  # Calling a name while addressing somebody else is not @ this bot.
        # Explicit private/sensitive hints always win, even if someone mentions the name.
        private = bool(re.search(r'别插话|不要插话|别接话|不要回复|不要参与|别参与|只跟.+说|这是秘密|替我保密|不要告诉别人|我的(?:密码|口令|验证码)\s*(?:是|为|[:：])', full_text))
        private |= bool(re.search(r'这是(?:我们俩|咱俩)的私聊|私聊.{0,8}(?:密码|秘密|验证码)|我的(?:密码|口令|验证码)(?:\s*$|\s*[：:])', full_text))
        general_topics = {'隐私', '密码', '我们俩', '私聊', '别插话', '不要插话'}
        private |= any(k.casefold() in full_text.casefold() for k in self.c['behavior']['private_keywords'] if k not in general_topics)
        if private:
            return None, 'private_or_other_dialogue'
        card_items, link_urls, forward_ids = self._extract_rich_segments(segments, full_text)
        has_images=any(isinstance(x,dict) and x.get('type') in ('image','mface') for x in segments)
        has_videos=any(isinstance(x,dict) and x.get('type') in ('video','short_video') for x in segments)
        if not text:
            if has_images and has_videos:text='[图片和视频]'
            elif has_images:text='[图片]'
            elif has_videos:text='[视频]'
            elif card_items or link_urls:
                c0 = card_items[0] if card_items else {}
                c_title = str(c0.get('title') or '').strip()
                c_desc = str(c0.get('desc') or '').strip()
                if c_title and c_desc and c_desc not in c_title:
                    card_label = f'{c_title} - {c_desc}'[:80]
                else:
                    card_label = (c_title or c_desc)[:80]
                text = ('[分享链接] ' + card_label) if card_label else '[分享链接]'
            elif forward_ids:text='[聊天记录]'
            elif not direct:return None, 'empty'
        mid = str(raw['message_id'])
        gh, uh = digest(group), digest(group + ':' + user)
        keys = [(digest(group + ':id:' + mid), 172800), (digest(group + ':' + user + ':text:' + text.casefold()), self.c['behavior']['content_dedup_seconds'])]
        # Image captions, forwards, poke notices and explicitly addressed native replies
        # can repeat across distinct requests/targets. Keep durable event-id dedup,
        # rather than treating a new quote or poke as the same request because its text matches.
        if has_images or has_videos or link_urls or forward_ids or mid.startswith('poke:') or (replies and explicit_target):keys=keys[:1]
        if self.store.dedup(keys, now, 172800):
            return None, 'duplicate'
        interest = any(k.casefold() in text.casefold() for k in self.c['behavior']['interest_keywords'])
        event = Event(group, user, mid, text, at, now, direct, interest, max(0, (now - at) * 1000))
        event.at_users = tuple(dict.fromkeys(q for q in ats if q != bot and q.isdigit()))
        event.record_id=getattr(self.trace_local,'record_id','')
        from_types=('image','mface')
        event.image_refs=[{k:v for k,v in (x.get('data') or {}).items() if k in ('url','file') and isinstance(v,str)} for x in segments if isinstance(x,dict) and x.get('type') in from_types][:2]
        event.video_refs=[{k:v for k,v in (x.get('data') or {}).items() if k in ('url','file') and isinstance(v,str)} for x in segments if isinstance(x,dict) and x.get('type') in ('video','short_video')][:1]
        event.card_items = card_items
        event.link_urls = link_urls
        event.forward_ids = forward_ids
        event.nickname=str((raw.get('sender') or {}).get('card') or (raw.get('sender') or {}).get('nickname') or user)
        event.reply_ids = tuple(replies)
        event.other_dialogue = bool(not direct and (ats or replies))
        event.mentioned_other = bool(ats and bot not in ats and not explicit_target)
        event.trigger = 'native_at' if bot in ats else ('native_reply' if explicit_target else ('called' if direct else 'ordinary_batch'))
        event.explicit_target = explicit_target
        event.quoted_other = bool((ats and bot not in ats) or (replies and not any(self.store.is_reply_to_self(x) for x in replies)) or (not explicit_target and any(x.get('type') in ('forward', 'node') for x in segments if isinstance(x, dict))))
        # Native mention back only when the sender used a native @ or native
        # reply to this bot. Text names are not identities and never qualify.
        event.mention_candidate = (user if (event.trigger in ('native_at', 'native_reply')
                                            and not event.quoted_other and user.isdigit())
                                   else '')
        event.has_only_face = bool(
            has_faces and not command_text and not has_images and not has_videos
            and not card_items and not link_urls and not forward_ids
        )
        if all(isinstance(x, dict) and x.get('type') in ('text', 'at', 'reply') for x in segments):
            event.local_sticker = fp.ban_meme_sticker(full_text, explicit_target, event.quoted_other, self.c)
            if event.local_sticker:
                event.direct = True
        return event, ''

    def observe_group_notice(self, raw):
        """Record non-reply group notices (emoji likes, joins, mutes, essence, uploads)."""
        if not isinstance(raw, dict):
            return
        group = str(raw.get('group_id') or '')
        if not group or group not in self.history:
            return
        ntype = str(raw.get('notice_type') or '')
        sub = str(raw.get('sub_type') or '')
        now = self.clock()
        note = ''
        if ntype == 'group_ban':
            uid = str(raw.get('user_id') or '')
            dur = int(raw.get('duration') or 0)
            with self.ready:
                if uid == str(self.c['bot_qq']):
                    if sub == 'ban' and dur > 0:
                        self.group_muted_until[group] = now + min(2592000, dur)
                        note = f'自己在本群被禁言（约{max(1, dur // 60)}分钟），暂停止发言'
                    elif sub == 'lift_ban':
                        self.group_muted_until.pop(group, None)
                        note = '自己在本群已解除禁言'
                else:
                    note = '有群友被禁言或解除禁言'
        elif ntype == 'group_increase':
            uid = str(raw.get('user_id') or '')
            note = f'新成员({uid})加入了群聊' if uid else '有新成员加入了群聊'
        elif ntype == 'group_msg_emoji_like':
            likes = raw.get('likes') or []
            labels = []
            for item in likes[:4]:
                if isinstance(item, dict) and item.get('emoji_id') is not None:
                    labels.append(_face_label(item.get('emoji_id')))
            op = str(raw.get('operator_id') or raw.get('user_id') or '')
            if op != str(self.c['bot_qq']):
                note = f'有人对群消息贴了表情 {", ".join(labels)}' if labels else '有人对群消息贴了表情回应'
        elif ntype == 'essence':
            mid = str(raw.get('message_id') or '')
            note = f'群消息#{mid}被{"设为" if sub == "add" else "移出"}精华' if mid else '群精华消息有更新'
        elif ntype == 'group_upload':
            fname = str(((raw.get('file') or {}).get('name')) or '')[:60]
            note = f'群文件上传：{fname}' if fname else '有人上传了群文件'
        elif ntype == 'notify' and sub in ('lucky_king', 'title', 'honor'):
            note = f'群内提醒({sub})'
        elif ntype == 'notify' and sub == 'poke':
            target_id = str(raw.get('target_id') or '')
            if target_id == str(self.c['bot_qq']):
                note = '有人在群里戳了戳自己'
                poke_fn = getattr(self.capabilities, 'observe_world_poke', None)
                if callable(poke_fn):
                    try:
                        poke_fn(group=group, actor_qq=str(raw.get('user_id') or ''))
                    except Exception:
                        pass
        if note:
            with self.mutex:
                self.group_notices[group].append({'at': now, 'type': ntype, 'note': note})

    def on_message_recalled(self, group, mid, *, operator_id='', user_id=''):
        """Cancel pending/active unsent work if the referenced message was recalled."""
        group = str(group or '')
        mid = str(mid or '')
        if not group or not mid or group not in self.history:
            return
        with self.ready:
            if len(self._recalled_mids) >= 512:
                self._recalled_mids.clear()
            self._recalled_mids.add((group, mid))
            pend = self.pending.get(group)
            if pend is not None:
                pe = pend[0]
                if str(getattr(pe, 'mid', '')) == mid or mid in (getattr(pe, 'reply_ids', ()) or ()):
                    self.pending.pop(group, None)
                    self.ready.notify_all()
            act = self.active_events.get(group)
            if act is not None and not getattr(act, 'send_started', False):
                if (act.mid == mid or mid in act.reply_ids
                        or mid in getattr(act, 'forward_source_message_ids', ())):
                    act.recalled_target = True
                    abort_cb = getattr(act, '_abort_http', None)
                    if callable(abort_cb):
                        try:
                            abort_cb()
                        except Exception:
                            pass
                    self.ready.notify_all()
            # Keep recall notice generic so recalled content is never repeated.
            self.group_notices[group].append({'at': self.clock(), 'type': 'group_recall', 'note': '刚有一条群消息被撤回'})

    @staticmethod
    def _extract_rich_segments(segments, text=''):
        """Extract QQ link cards, public URLs, and forward IDs from message segments."""
        return extract_rich_segments(segments, text)

    @classmethod
    def _attach_rich_segments(cls, event, segments, text=''):
        card_items, link_urls, forward_ids = cls._extract_rich_segments(segments, text)
        event.card_items = card_items
        event.link_urls = link_urls
        event.forward_ids = forward_ids

    def _heartflow(self):
        hf = getattr(self, 'heartflow', None)
        if hf is None:
            hf = heartflow.HeartflowTracker(getattr(self, 'store', None), clock=getattr(self, 'clock', time.time))
            self.heartflow = hf
        return hf

    def _event_is_bot(self, e):
        uid = str(getattr(e, 'user', '') or '')
        if uid and uid in self._known_bot_qqs(getattr(e, 'group', '')):
            return True
        capabilities = getattr(self, 'capabilities', None)
        if capabilities and callable(getattr(capabilities, '_is_bot_event', None)):
            try:
                if capabilities._is_bot_event(e):
                    return True
            except Exception:
                pass
        closure = getattr(self, 'closure', None)
        if closure and callable(getattr(closure, 'is_bot_sender', None)):
            try:
                if closure.is_bot_sender(getattr(e, 'group', ''), uid, getattr(e, 'nickname', '')):
                    return True
            except Exception:
                pass
        try:
            from chatlocal.closure import is_likely_bot_name
            if is_likely_bot_name(getattr(e, 'nickname', '')):
                return True
        except Exception:
            pass
        return False

    def _known_bot_qqs(self, group=''):
        bots = {str(self.c.get('bot_qq') or '')}
        bots |= {str(q) for q in (self.c.get('known_bot_ids') or ()) if str(q).strip()}
        closure = getattr(self, 'closure', None)
        if closure and group and callable(getattr(closure, 'enabled_bot_qqs', None)):
            try:
                bots |= {str(q) for q in closure.enabled_bot_qqs(str(group)) if str(q).strip()}
            except Exception:
                pass
        return {b for b in bots if b}

    def _meme_hit(self, e, *, quick=True):
        if not self.capabilities or not callable(getattr(self.capabilities, 'group_memes_hints', None)):
            return False
        try:
            try:
                return bool(self.capabilities.group_memes_hints(e, quick=quick))
            except TypeError:
                return bool(self.capabilities.group_memes_hints(e))
        except Exception:
            return False

    def _immediate_mention(self, e):
        if getattr(e, 'trigger', '') not in ('native_at', 'native_reply') or not e.direct:
            return False
        text = str(getattr(e, 'text', '') or '').strip()
        return bool(any(ch.isalnum() for ch in text) and not fp.UNFINISHED.search(text)
                    and not fp.MEDIA_PLACEHOLDER.match(text)
                    and not (getattr(e, 'image_refs', None) or getattr(e, 'video_refs', None)
                             or getattr(e, 'card_items', None) or getattr(e, 'forward_ids', None)))

    def _ordinary_reply_overtaken(self, event):
        """Use strong local evidence that a human exchange already owns the turn."""
        if (event.direct or event.bypass_probability or event.topic
                or event.trigger != 'ordinary_batch' or event.group.startswith('private:')):
            return False
        with self.mutex:
            history = list(self.history.get(event.group, ()))
        humans = [row for row in history
                  if abs(row.received - event.received) <= 25
                  and row.text and not self._event_is_bot(row)]
        index = next((i for i, row in enumerate(humans) if row.mid == event.mid), None)
        if index is None:
            return False
        before, after = humans[max(0, index - 2):index], humans[index + 1:index + 7]
        if len(before) == 2 and not re.search(r'换个话题|另外问|新问题|请问|群友|大家|有人知道', event.text):
            opening, response = before
            if opening.user == event.user != response.user and not response.direct:
                if opening.mid in response.reply_ids and len(event.text) <= 32:
                    return True
                if (fp.QUESTION.search(opening.text) and re.search(r'你(?:那边|那儿|在哪|到了|几点)', opening.text)
                        and not fp.QUESTION.search(response.text) and not response.other_dialogue
                        and re.match(r'^那(?:我|你)(?:去|来|等|给|带|发|先|就)', event.text)
                        and not re.search(r'不知道|不清楚|不确定', response.text)):
                    return True
        if not fp.QUESTION.search(event.text):
            return False
        answer_seen = False
        for row in after:
            if row.direct or row.bypass_probability:
                break
            if row.user == event.user:
                return answer_seen and bool(re.fullmatch(
                    r'(?:好(?:的|嘞|吧)?[，, ]*)?(?:谢了|谢谢(?:你|啦|了)?|明白了|懂了|知道了|收到(?:了)?|解决了)[。！!～~ ]*',
                    row.text.strip()))
            if ((not row.other_dialogue or event.mid in row.reply_ids)
                    and len(row.text.strip()) >= 2 and not fp.QUESTION.search(row.text)
                    and not re.search(r'不知道|不清楚|没找到|不了解|不确定', row.text)):
                answer_seen = True
        return False

    def _start_reply_dispatch(self, event):
        with self.ready:
            if event.superseded:
                self.note('superseded_by_sender')
                return False
            if self._ordinary_reply_overtaken(event):
                event.delivery_state = 'blocked'
                self.note('conversation_moved_on')
                return False
            event.send_started = True
            return True

    def _batch_delay(self, e):
        """Give an unfinished sentence or bare image burst one beat for follow-up captions."""
        if self._immediate_mention(e):
            return 0.0
        base = float(self.c['behavior']['batch_seconds'])
        hf = self._heartflow().attention_context(getattr(e, 'group', ''))
        if getattr(e, 'attention_action', '') == 'reply_later':
            settings = self.closure.settings(e.group) if self.closure else {}
            try:
                later = float(settings.get('attention_later_seconds',
                                           self.c['behavior'].get('attention_later_seconds', 20)))
            except (TypeError, ValueError):
                later = 20.0
            if hf.get('in_focus'):
                later = min(later, 15.0)
            base = max(base, max(5.0, min(120.0, later)))
        text = str(getattr(e, 'text', '') or '').strip()
        if (not str(getattr(e, 'group', '') or '').startswith('private:')
                and float(self.c['behavior'].get('batch_seconds', 0) or 0) >= 0.1
                and (getattr(e, 'image_refs', None) or getattr(e, 'video_refs', None))
                and fp.MEDIA_PLACEHOLDER.match(text)):
            base = max(base, 2.2)
        if fp.UNFINISHED.search(text):
            return max(base, 2.0)
        return base

    def ingest(self, raw):
        self.trace_local.event=None
        self.trace_local.record_id=''
        logged=self.closure is not None and raw.get('post_type')=='message' and raw.get('message_type') in ('group','private')
        if logged:
            try:
                rid,duplicate=self.closure.begin(raw,admin=self.c['admin']['admin_qq'],allowed_groups=self.c['authorized_groups'])
                if duplicate:return self.note('duplicate')
                self.trace_local.record_id=rid
            except RuntimeError:
                # Local administrator stop commands remain available during a
                # projection outage. Automatic work never starts without a row.
                try:
                    local=self.local_control(raw,self.clock())
                    if local is not None:return local
                except Exception as exc:
                    self.audit.write('local_control_failed',exception_type=type(exc).__name__)
                return self.note('persistent_log_unavailable')
        if isinstance(self.sender,GatewayTransport) and raw.get('post_type')=='message':
            event=Event(str(raw.get('group_id') or 'private:'+str(raw.get('user_id',''))),str(raw.get('user_id','')),str(raw.get('message_id','')),'',self.clock(),self.clock(),True,False,0)
            self.sender.set_event(event)
        try:
            result=self._ingest_impl(raw)
            if logged:
                rid=self.trace_local.record_id
                if result in ('queued','inflight_queued','cooldown_wait'):
                    self.closure.update(rid,state='queued',reason=result)
                elif result not in ('batch_coalesced','private_dialogue'):
                    timing={}
                    if result=='stale_event':
                        try:
                            delta=self.clock()-float(raw.get('time'))
                            if math.isfinite(delta):timing['event_age_seconds']=round(delta,3)
                        except (TypeError,ValueError):pass
                    self.closure.update(rid,state='blocked' if result not in ('admin_pause','admin_resume','admin_status','topup_applied','retired_command','search_approval_handled') else 'handled',reason=result,**timing)
            return result
        except (sqlite3.Error,OSError,RuntimeError) as exc:
            if logged:
                try:self.closure.update(self.trace_local.record_id,state='failed',reason=getattr(exc,'code','processing_error'),exception_type=type(exc).__name__)
                except Exception as update_exc:
                    self.audit.write('closure_update_failed',record_id=str(self.trace_local.record_id or ''),exception_type=type(update_exc).__name__)
            return self.note('processing_error')
        finally:
            if isinstance(self.sender,GatewayTransport):
                self.sender.clear_event()

    def _ingest_impl(self, raw):
        self.trace_local.event=None
        start = time.perf_counter()
        now = self.clock()
        local = self.local_control(raw, now)
        if local is not None:
            return local
        if raw.get('post_type') == 'message' and raw.get('message_type') == 'private':
            if self.stopping.is_set():
                return self.note('stopped')
            if now < float(self.store.get('last_clock', '0')) - 1:
                self.store.trip('clock_moved_backwards')
                return self.note('clock_moved_backwards')
            return self.ingest_private(raw, now)
        with self.ready:
            if self.stopping.is_set():
                return self.note('stopped')
            if now < float(self.store.get('last_clock', '0')) - 1:
                self.store.trip('clock_moved_backwards')
                return self.note('clock_moved_backwards')
            if (raw.get('post_type') == 'message' and raw.get('message_type') == 'group'
                    and str(raw.get('group_id', '')) in self.c['authorized_groups']):
                blocked = self._group_presence_block(str(raw['group_id']), now)
                if blocked:
                    return self.note(blocked)
            # Presence verification can block on QQ; age messages against the
            # actual parsing time, not the timestamp from before that wait.
            now = self.clock()
            event, reason = self.parse(raw, now)
            if event is None:
                return self.note(reason)
            if event.admin:
                # Local only: no model, no QQ send, no queue and no backlog replay.
                self.set_paused(event.admin == 'pause')
                self.audit.write('admin_command', action=event.admin, group_hash=digest(event.group), admin_hash=digest(event.user))
                return self.note('admin_' + event.admin)
            if self.store.get('accept_after') and event.at <= float(self.store.get('accept_after')):
                return self.note('recovery_backlog_discarded')
            event.generation_epoch = self.generation_epoch
            event.personality_id = self.personality_id
            self.trace_local.event=event
            self.history[event.group].append(event)
            self.trace(event,'received',trigger=event.trigger,reply_ids=list(event.reply_ids))
            if self._handle_search_approval(event, now):
                return self.note('search_approval_handled')
            if event.other_dialogue:
                if self.c['mode'] == 'live' and not str(event.group).startswith('private:'):
                    can_reply = getattr(self.sender, 'can_reply', None)
                    if not callable(can_reply) or can_reply(event.group):
                        self._enqueue_observe(event)
                self.trace(event,'skipped',reason='private_or_other_dialogue')
                return self.note('private_or_other_dialogue')
            self.behavior.human(event.group, self.history[event.group])
            is_bot=self._event_is_bot(event)
            self_names = self.self_address_names()
            other_names = self.other_address_names()
            other_bot_addressed = fp.is_other_addressed(
                event.text,
                self_names=self_names,
                other_names=other_names,
                direct=event.direct,
                mentioned_other=getattr(event, 'mentioned_other', False),
            )
            is_admin_sender = bool((self.c.get('admin') or {}).get('admin_qq') and str(event.user) == str(self.c['admin']['admin_qq']))
            active=self.active_events.get(event.group)
            active_recent=bool((not is_bot) and (not other_bot_addressed) and active and active.direct and active.user==event.user and (now-float(getattr(active,'received',now)))<=45.0)
            has_media_seg=bool(getattr(event,'image_refs',None) or getattr(event,'video_refs',None))
            followup=bool(active_recent and (event.direct or has_media_seg or (is_admin_sender and bool(fp.QUESTION.search(event.text or ''))) or ((re.match(r'^(?:那|接着|刚才|你刚|继续|第二点|改问|补充|对[，,的]|这[张个]|看这|还有|不是|我是说|好吧|行吧|等下|等等)',event.text) or re.search(r'(?:这[张个]呢|那这张|看看这[张个])',event.text)) and not re.search(r'换个话题|另外问|新问题',event.text))))
            routed = self.route_group_task(event) if self.c['mode'] == 'live' else None
            if routed is not None:
                return routed
            if self.store.blocked():
                return self.note(self.store.blocked())
            if self.c['mode'] == 'observe':
                return self.note('observe_no_model')
            # A group that is read but not allowed to reply never reaches the
            # model: reading must not silently become spending or speaking.
            can_reply = getattr(self.sender, 'can_reply', None)
            if callable(can_reply) and not can_reply(event.group):
                return self.note('read_only_group')
            self._enqueue_observe(event)
            recent_two = [x for x in self.history[event.group] if not self._event_is_bot(x) and now - x.received < 45][-6:]
            two_person = (not event.direct) and len(recent_two) >= 4 and len({x.user for x in recent_two}) == 2
            meme_hit = False if is_bot else self._meme_hit(event)
            if event.group in self.inflight:
                if not is_bot and (event.direct or followup):
                    priority = self._immediate_mention(event)
                    old = self.pending.get(event.group)
                    if old and self._immediate_mention(old[0]) and not priority and not event.explicit_target:
                        if old[0].user == event.user:
                            if self.closure:
                                self.closure.update(event.record_id, state='merged', reason='batch_merged',
                                                    response_record=old[0].record_id)
                            return self.note('batch_coalesced')
                        return self.note('busy_drop')
                    event.bypass_probability = True
                    event.direct = True
                    if followup and event.trigger == 'ordinary_batch':
                        event.trigger = 'inflight_followup'
                    if old and self.closure:
                        if old[0].user == event.user:
                            self.closure.update(old[0].record_id, state='merged', reason='superseded',
                                                response_record=event.record_id)
                        else:
                            self.closure.update(old[0].record_id, state='cancelled', reason='superseded')
                    self.pending[event.group] = (event, now + self._batch_delay(event))
                    if active is not None and not getattr(active, 'send_started', False):
                        yield_to_native = (priority and not active.direct
                                           and active.trigger == 'ordinary_batch'
                                           and not active.bypass_probability)
                        if followup or yield_to_native:
                            active.superseded = True
                            if yield_to_native:
                                self.trace(active, 'priority_yield', reason='native_request_waiting')
                            abort = getattr(active, '_abort_http', None)
                            if followup and callable(abort):
                                try:
                                    abort()
                                except Exception:
                                    pass
                    self.ready.notify_all()
                    return self.note('inflight_queued')
                if not is_bot:
                    self._heartflow().observe_event(event, is_bot=False, bot_qq=self.c['bot_qq'], meme_hit=meme_hit, two_person=two_person)
                    self._heartflow().record_skip(event, 'busy_drop')
                return self.note('busy_drop')
            continuation = False
            if not event.direct and not is_bot and not other_bot_addressed:
                recently_sent = self.store.recent_send(digest(event.group), digest(event.group + ':' + event.user), now, min(35,self.c['behavior']['continuation_seconds']))
                short_question = bool(len((event.text or '').strip()) <= 16 and '?' in (event.text or '').replace('？', '?'))
                cont_cue = bool(re.match(r'^(?:那[么你还这就]|那.{0,24}(?:也|一样|呢|怎么)|所以|还有[呢吗一]|接着|刚才|你刚|你说的|对[，,的]|是的|嗯[，,]|为什么|怎么说|为啥|怎么了?|因为|然后|第二点|继续(?:$|[^0-9A-Za-z\u4e00-\u9fff]|说|写|聊|讲|啊|呀|吧)|哪有|才没有|不是吧|真的[吗假]|笑死|何意味|好吧|行吧|确实|这[张个]|看这|来一个|再来)',event.text))
                continuation = bool(recently_sent and (cont_cue or short_question) and not re.search(r'换个话题|另外问|新问题|不相关',event.text))
            # An explicit request over the bot's own actions (send/save a sticker,
            # read a page, remember a fact) is admitted without the ordinary roll.
            # Content rules stay narrow: reported, hypothetical and past-tense
            # questions do not match, and two-person dialogue still exits later.
            sticker_thread = False
            if research.sticker_followup(event.text):
                last = self.last_sticker_send.get(event.group)
                if last and now - last <= 180:
                    sticker_thread = True
            action_intent = False if (event.direct or other_bot_addressed) else (research.action_intent(event.text, self_names, link_urls=getattr(event, 'link_urls', ())) or sticker_thread)
            event.bypass_probability = bool(continuation or action_intent)
            event.action_intent = bool(action_intent)
            event.sticker_thread = sticker_thread
            if continuation: event.trigger='continuation'
            elif action_intent: event.trigger='action_intent'
            self.trace(event,'admission',trigger=event.trigger,direct=event.direct,continuation=continuation,action_intent=bool(action_intent),sticker_thread=sticker_thread)
            self._heartflow().observe_event(event, is_bot=is_bot, bot_qq=self.c['bot_qq'], meme_hit=meme_hit, two_person=two_person)
            try:
                attention = self.attention(event)
            except Exception:
                attention = None
            if attention:
                event.attention = attention
                try:
                    if self.closure:
                        self.closure.update(event.record_id, attention=attention)
                except Exception as exc:
                    self.audit.write('attention_closure_update_failed', record_id=str(getattr(event, 'record_id', '') or ''), exception_type=type(exc).__name__)
                self.trace(event,'attention',**attention)
                if attention['action'] in ('ignore','observe'):
                    if not is_bot:
                        self._heartflow().record_skip(event, 'attention_' + attention['action'])
                    self.audit.write('attention_skip',action=attention['action'],score=attention['score'])
                    return self.note('attention_'+attention['action'])
                if attention['action']=='reply_later':
                    event.attention_action='reply_later'
            # Ordinary human batches are eligible without an interest keyword; roll after batching.
            if two_person:
                if not is_bot:
                    self._heartflow().record_skip(event, 'two_person_dialogue')
                return self.note('two_person_dialogue')
            # A search-looking message from unrelated dialogue does not bypass the ordinary roll.
            old = self.pending.get(event.group)
            if old:
                if self._immediate_mention(old[0]) and not event.direct and not event.local_sticker:
                    if self.closure:
                        self.closure.update(event.record_id, state='merged', reason='batch_merged',
                                            response_record=old[0].record_id)
                    return self.note('batch_coalesced')
                if (event.local_sticker and not old[0].local_sticker) or (event.direct and not old[0].direct) or (event.user==old[0].user and not old[0].local_sticker):
                    event.direct=event.direct or old[0].direct
                    event.bypass_probability=event.bypass_probability or old[0].bypass_probability
                    if self.closure:self.closure.update(old[0].record_id,state='merged',reason='superseded',response_record=event.record_id)
                    due = old[1]
                    if self._immediate_mention(event):
                        blocked, _ = self.store.send_block(
                            self.c, digest(event.group), digest(event.group + ':' + event.user), False, now)
                        if not blocked:
                            due = min(due, now)
                            self.ready.notify()
                    self.pending[event.group] = (event, due)
                    if self.closure:self.closure.update(event.record_id,state='queued',reason='batch_trigger')
                elif self.closure:self.closure.update(event.record_id,state='merged',reason='batch_merged',response_record=old[0].record_id)
                return self.note('batch_coalesced')
            reason, wait = self.store.send_block(self.c, digest(event.group), digest(event.group + ':' + event.user), not event.direct, now)
            if reason:
                # Cooldown is merged into a bounded wait instead of dropping a valid continuation.
                if (event.direct or continuation) and 0 < wait <= self.c['behavior']['max_wait_seconds'] and (now - event.at) + wait <= self.c['behavior']['max_event_age_seconds']:
                    if len(self.pending) >= self.c['behavior']['queue_groups']:
                        return self.note('queue_full')
                    self.pending[event.group] = (event, now + wait)
                    self.ready.notify()
                    self.audit.write('cooldown_wait', reason=reason, wait_ms=int(wait * 1000))
                    return self.note('cooldown_wait')
                return self.note(reason)
            if len(self.pending) >= self.c['behavior']['queue_groups']:
                return self.note('queue_full')
            self.pending[event.group] = (event, now + self._batch_delay(event))
            self.ready.notify()
            self.audit.write('accepted', direct=event.direct, continuation=continuation, receive_delay_ms=event.delay_ms, local_filter_ms=(time.perf_counter() - start) * 1000)
            return self.note('queued')

    def admit_driver_action(self, e):
        if self.p203 and not hasattr(e, 'driver_action'):
            owners, control = self.p203['owners'], self.p203['control']
            group = e.group if e.group.startswith('private:') else self.c['bot_qq'] + ':group:' + e.group
            owner = owners.owner(group)
            e.p203_generation = owner['generation'] if owner else 0
            e.driver_action = 'ctrl-' + digest(self.c['bot_qq'] + ':' + e.group + ':' + e.mid)
            admission = owners.begin_action(dict(action_id=e.driver_action, group_id=group,
                driver='controller', generation=e.p203_generation, control=control, message_key=e.mid))
            if not admission['send_allowed']:
                raise RuntimeBlocked(admission['reason'])
            def check_owner():
                verdict = owners.check_action(e.driver_action, control)
                if not verdict['send_allowed']:
                    raise RuntimeBlocked(verdict['reason'])
            e.send_guard = check_owner

    def error(self, kind):
        n = int(self.store.get('consecutive_errors', '0')) + 1
        self.store.set('consecutive_errors', n)
        self.audit.write('failure', kind=kind, consecutive=n)
        if kind in ('http_401', 'http_403'):
            self.store.trip('model_authentication_failed')
        if n >= self.c['errors']['consecutive_threshold']:
            self.store.trip('consecutive_errors')

    def process_one(self, force=False):
        with self.ready:
            now = self.clock()
            eligible = [(g, e, due) for g, (e, due) in self.pending.items()
                        if g not in self.inflight and (force or due <= now)]
            if not eligible:
                return False
            group, event, _ = min(eligible, key=lambda row: (
                not self._immediate_mention(row[1]), not row[1].direct, row[2]))
            del self.pending[group]
            self.inflight.add(group)
            self.active_events[group]=event
            self.trace_local.event=event
            event.last_reason=''
        try:
            if self.generation_block(event):
                return True
            if self.closure:
                status=self.closure.ledger.status()
                if status['remaining_tokens'] is None or status['remaining_tokens']<=0:
                    if status['remaining_tokens']==0:self._notify_token_shortage(1,event)
                    event.delivery_state='blocked'
                    self.note('budget_exceeded' if status['remaining_tokens']==0 else 'budget_unavailable')
                    return True
            if self._ordinary_reply_overtaken(event):
                event.delivery_state = 'blocked'
                self.note('conversation_moved_on')
                return True
            allowed = self.participate(event)
            if not allowed:
                event.delivery_state='blocked'
                reason=event.emotion_draw.get('decision_reason','probability_skip')
                event.delivery_reason=reason
                if not self._event_is_bot(event):
                    self._heartflow().record_skip(event, reason)
                self.trace(event,'skipped',reason=reason)
                self.note(reason)
                return True
            self._reply(event)
        finally:
            native=getattr(event,'native_media_outcome',None)
            if native and native.get('state') in ('SUCCEEDED','UNKNOWN'):
                now=self.clock()
                self.sticker_last_turn[event.group]=True
                if native.get('state')=='SUCCEEDED':
                    self.last_sticker_send[event.group]=now
                    behavior=self.c.get('behavior',{}) or {}
                    def sticker_int(name,default):
                        try:return max(1,int(behavior.get(name,default)))
                        except (TypeError,ValueError):return default
                    window=sticker_int('sticker_group_window',600)
                    limit=sticker_int('sticker_group_limit',5)
                    cooldown=sticker_int('sticker_group_cooldown',300)
                    times=[t for t in self.sticker_send_times.get(event.group,[]) if now-t<window]
                    times.append(now)
                    self.sticker_send_times[event.group]=times
                    aid=getattr(event,'native_media_aid','')
                    if aid:
                        if len(self.sticker_last_used) >= 512:
                            self.sticker_last_used = {k: v for k, v in self.sticker_last_used.items() if now - v < 3600}
                        self.sticker_last_used[(event.group,aid)]=now
                    if len(times)>=limit:
                        # Reaching the limit pauses the whole group; the count
                        # starts over when the pause ends.
                        self.sticker_group_cooldown[event.group]=now+cooldown
                        self.sticker_send_times[event.group]=[]
            elif getattr(event,'delivery_state','') in ('sent','partial'):
                self.sticker_last_turn[event.group]=False
            if self.closure and event.record_id:
                state=getattr(event,'delivery_state','cancelled')
                segments=getattr(event,'delivery_segments',[])
                if native:
                    if native['state']=='UNKNOWN':state='unknown'
                    elif native['state']=='SUCCEEDED' and state not in ('sent','partial'):state='partial' if segments else 'sent'
                    segments=[dict(kind='native_sticker',state=native['state'],operation_id=native['id'],receipt=native.get('result'))]+segments
                try:self.closure.settle(event.record_id,state,reason=getattr(event,'delivery_reason',getattr(event,'last_reason','not_sent')),segments=segments,response=getattr(event,'response_text',''))
                except RuntimeError:self.closure.error='persistent_log_unavailable'
            with self.ready:
                self.inflight.discard(group)
                self.active_events.pop(group,None)
            self._finalize_driver_action(event)
            self._flush_thought_trace(event)
            if isinstance(self.sender, GatewayTransport):
                self.sender.clear_event()
            self.trace_local.event=None
        return True

    def attention(self, e):
        if (e.topic or e.direct or e.bypass_probability or getattr(e, 'action_intent', False)
                or getattr(e, 'local_sticker', '') or e.group.startswith('private:')):
            return None
        name = ''
        if self.capabilities and callable(getattr(self.capabilities, 'character_name', None)):
            try:
                name = str(self.capabilities.character_name(e) or '')
            except Exception:
                name = ''
        text = str(getattr(e, 'text', '') or '')
        if name and len(name) >= 2 and name in text:
            return dict(action='react', score=1.0, features=dict(name_call=1),
                        reasons=['name_call'], later_seconds=0, thresholds={})
        settings = self.closure.settings(e.group) if self.closure else {}
        enabled = bool(self.c['behavior'].get('attention_enabled', True)) and bool(settings.get('attention_enabled', True))
        if not enabled:
            return None
        relationship = {}
        if self.capabilities and callable(getattr(self.capabilities, 'relationship_bias', None)):
            try:
                relationship = self.capabilities.relationship_bias(e) or {}
            except Exception:
                relationship = {}
        rest = bool(self.capabilities and callable(getattr(self.capabilities, 'rest_active', None))
                    and self.capabilities.rest_active(e.group))
        admin_qq = str((self.c.get('admin') or {}).get('admin_qq') or '')
        is_admin = bool(admin_qq and str(getattr(e, 'user', '') or '') == admin_qq)
        config = dict(settings) if settings else dict(self.c['behavior'])
        return fp.attention(e, list(self.history.get(e.group, ())), config=config,
                            relationship_factor=relationship.get('factor', 1.0), rest=rest,
                            streak=self._silence_streak.get(e.group, 0),
                            bot_id=str(self.c.get('bot_qq', '')), now=self.clock(),
                            heartflow=self._heartflow().attention_context(e.group, now=self.clock()),
                            bot_qqs=self._known_bot_qqs(e.group), meme_hit=self._meme_hit(e),
                            self_names=self.self_address_names(),
                            other_names=self.other_address_names(),
                            mentioned_other=getattr(e, 'mentioned_other', False),
                            is_admin=is_admin)

    def participate(self, e):
        if hasattr(e,'emotion_draw'):return e.emotion_draw['allowed']
        attention = getattr(e, 'attention', None)
        if self.closure:
            decision=self.closure.decide(e,self.rng,attention=attention)
        else:
            direct=e.direct or e.bypass_probability
            if attention and not direct:
                allowed=attention.get('action') in ('react','reply_later')
                decision=dict(allowed=allowed,rolled=False,rng=None,
                              threshold=attention.get('score'),base_probability=attention.get('score'),
                              final_probability=attention.get('score'),weight=100,
                              object_policy=dict(weight=100,enabled=0),object_state={},
                              trigger=e.trigger or 'ordinary',
                              decision_reason='attention_'+str(attention.get('action')),
                              policy_version='closure-1',attention=attention)
            else:
                probability=self.c['behavior'].get('topic_probability',.1) if e.topic else self.c['behavior'].get('ordinary_probability',self.c['behavior']['proactive_probability'])
                value=None if direct else self.rng.random()
                allowed=bool(direct or value<probability)
                decision=dict(allowed=allowed,rolled=not direct,rng=value,threshold=None if direct else probability,final_probability=1 if direct else probability,decision_reason=(e.trigger if direct else ('ordinary_roll' if allowed else 'probability_skip')))
        e.emotion_draw=decision;e.closure_allowed=decision['allowed']
        attention_action = str((decision.get('attention') or {}).get('action') or '') \
            if isinstance(decision.get('attention'), dict) else ''
        if attention_action in ('observe', 'ignore'):
            self._silence_streak[e.group] = self._silence_streak.get(e.group, 0) + 1
        elif attention_action in ('react', 'reply_later') or e.direct or getattr(e, 'topic', False):
            self._silence_streak[e.group] = 0
        if decision['allowed']:
            serious=bool(fp.SERIOUS.search(e.text))
            # One expression direction per event.  Do not let the narrow p203 label
            # shadow the richer mood/thunder pool, and do not rotate it once per model
            # call: the composed hint is cached on the event for all stages.
            e.expression_hint=self.expression_hint(e,serious)
        self.trace(e,'participation',**decision)
        return decision['allowed']

    def search_tools(self):
        return research.tools() if self.searcher and self.c['search']['enabled'] else None

    def _run_search(self, query, conversation=None, searcher=None, event=None):
        searcher = searcher or self.searcher
        blocked = getattr(searcher, 'blocked_reason', None)
        if callable(blocked):
            reason = (blocked(conversation) if isinstance(searcher, ManagedSearchClient)
                      else blocked())
            if reason:
                self.note(reason)
                self.audit.write('search_blocked', reason=reason)
                self.store.set('search_last_at', self.clock())
                self.store.set('search_last_ok', '0')
                self.store.set('search_last_error', 'blocked:' + reason)
                return {'ok': False, 'results': [], 'fetched': None, 'error': 'blocked:' + reason}
        if (getattr(self, 'search_quota_enabled', False) and event is not None
                and not getattr(event, 'search_approved', False)
                and not getattr(event, 'search_counted', False)):
            group = str(getattr(event, 'group', ''))
            admin = str(self.c['admin']['admin_qq'])
            bot = str(self.c.get('bot_qq', ''))
            if (group and not group.startswith('private:')
                    and group in self.c.get('authorized_groups', ())
                    and str(getattr(event, 'user', '')) not in (admin, bot)
                    and not getattr(event, 'topic', False)):
                from chatlocal import search_policy
                policy_path = self._search_policy_path()
                try:
                    gate = search_policy.check(group, self.clock(), path=policy_path)
                except (OSError, sqlite3.Error):
                    self.trace(event, 'search_quota_unavailable')
                    gate = dict(allowed=True, reason='', count=0, cooldown_until=0)
                if gate['allowed']:
                    event.search_counted = True
                if not gate['allowed']:
                    try:
                        pending = search_policy.request(
                            group, getattr(event, 'user', ''), query,
                            getattr(event, 'mid', ''), getattr(event, 'record_id', ''),
                            self.clock(), path=policy_path)
                    except (OSError, sqlite3.Error):
                        return {'ok': False, 'results': [], 'fetched': None,
                                'error': 'approval_required'}
                    if pending.get('created'):
                        notice = (f"@{admin} {getattr(event, 'user', '')} 请求联网搜索"
                                  f"「{str(query)[:100]}」，本群搜索额度已用完或正在冷却，"
                                  "是否批准？回复“可以”或“不行”。")
                        if self._send_group_notice(group, notice, (admin,)) is None:
                            self.trace(event, 'search_approval_notify_failed')
                    self.trace(event, 'search_quota', reason=gate['reason'],
                               count=gate['count'], cooldown_until=gate['cooldown_until'])
                    return {'ok': False, 'results': [], 'fetched': None,
                            'error': 'approval_pending' if not pending.get('created')
                            else 'approval_required'}
        attempt, reason, _ = self.store.reserve_tool(self.c, 'search', self.clock())
        if attempt is None:
            self.note(reason)
            self.audit.write('search_skip', reason=reason)
            self.store.set('search_last_at', self.clock())
            self.store.set('search_last_ok', '0')
            self.store.set('search_last_error', reason)
            return {'ok': False, 'results': [], 'fetched': None, 'error': reason}
        try:
            result = (searcher.search(query, conversation=conversation)
                      if isinstance(searcher, ManagedSearchClient) else searcher.search(query))
        except SearchBlocked as exc:
            self.store.cancel_tool(attempt)
            result = {'ok': False, 'results': [], 'error': 'blocked:' + exc.reason}
        except Exception:
            result = {'ok': False, 'results': [], 'error': 'search_failed'}
        if not result.get('error', '').startswith('blocked:'):
            self.store.finish_tool(attempt, 'complete' if result.get('ok') else 'unknown')
        self.store.set('search_last_at', self.clock())
        self.store.set('search_last_ok', '1' if result.get('ok') else '0')
        self.store.set('search_last_error', result.get('error', ''))
        self.store.set('search_last_count', len(result.get('results') or []))
        self.audit.write('search_result', ok=bool(result.get('ok')), results=len(result.get('results') or []), error=result.get('error', ''))
        if not result.get('ok'):
            return {'ok': False, 'results': [], 'fetched': None, 'error': result.get('error', 'search_failed')}
        return {'ok':True,'results':result['results'],'error':''}

    def _search_policy_path(self):
        access = getattr(getattr(self, 'closure', None), 'access', None)
        path = getattr(access, 'path', None)
        return pathlib.Path(path).with_name('search-policy.sqlite3') if path else None

    def _send_group_notice(self, group, text, mention=()):
        sender = getattr(self, 'sender', None)
        if sender is None:
            return None
        try:
            if mention and callable(getattr(sender, 'send_mention', None)):
                return sender.send_mention(group, text, mention)
            return sender.send(group, text)
        except (OSError, RuntimeError, TypeError, ValueError):
            return None

    def _handle_search_approval(self, event, now):
        if not getattr(self, 'search_quota_enabled', False):
            return False
        admin = str(self.c['admin']['admin_qq'])
        group = str(getattr(event, 'group', ''))
        if not group or group.startswith('private:') or str(getattr(event, 'user', '')) != admin:
            return False
        from chatlocal import search_policy
        decision = search_policy.decide(group, admin, getattr(event, 'text', ''), now,
                                        path=self._search_policy_path())
        if not decision:
            return False
        requester = str(decision.get('requester') or '')
        if decision.get('status') == 'approved':
            synthetic = Event(group=group, user=requester, mid=str(decision.get('mid') or ''),
                              text='搜一下 ' + str(decision.get('query') or ''),
                              at=now, received=now, direct=True, interested=True, delay_ms=0)
            synthetic.record_id = str(decision.get('record_id') or '')
            synthetic.search_approved = True
            synthetic.bypass_probability = True
            synthetic.action_intent = True
            synthetic.trigger = 'search_approved'
            synthetic.personality_id = self.personality_id
            synthetic.generation_epoch = self.generation_epoch

            def run():
                self.trace_local.event = synthetic
                with self.ready:
                    self.active_events[group] = synthetic
                try:
                    self._reply(synthetic)
                except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                    self.trace(synthetic, 'search_approval_reply_failed',
                               exception_type=type(exc).__name__)
                finally:
                    with self.ready:
                        self.inflight.discard(group)
                        if self.active_events.get(group) is synthetic:
                            self.active_events.pop(group, None)
                        self.ready.notify_all()
                    self.trace_local.event = None

            queued_pending = False
            with self.ready:
                if group in self.inflight:
                    self.pending[group] = (synthetic, now)
                    self.ready.notify_all()
                    queued_pending = True
                else:
                    self.inflight.add(group)
                    self.active_events[group] = synthetic
            if not queued_pending:
                threading.Thread(target=run, name='search-approved-reply', daemon=True).start()
            self.trace(event, 'search_approval', decision='approved', requester=digest(requester))
        else:
            if self._send_group_notice(group, '管理员没批准，这次不搜了。', (requester,)) is None:
                self.trace(event, 'search_approval_notify_failed')
            self.trace(event, 'search_approval', decision='denied', requester=digest(requester))
        return True

    def _run_fetch(self,url,conversation=None,searcher=None):
        searcher = searcher or self.searcher
        blocked = getattr(searcher, 'blocked_reason', None)
        if callable(blocked):
            reason = (blocked(conversation) if isinstance(searcher, ManagedSearchClient)
                      else blocked())
            if reason:
                self.audit.write('fetch_blocked', reason=reason)
                return {'ok':False,'error':'blocked:'+reason}
        attempt,reason,_=self.store.reserve_tool(self.c,'fetch',self.clock())
        if attempt is None:
            self.note(reason);return {'ok':False,'error':reason}
        try:
            result=(searcher.fetch(url,conversation=conversation)
                    if isinstance(searcher,ManagedSearchClient) else searcher.fetch(url))
        except SearchBlocked as exc:
            self.store.cancel_tool(attempt)
            self.audit.write('fetch_blocked',reason=exc.reason)
            return {'ok':False,'error':'blocked:'+exc.reason}
        except Exception: result={'ok':False,'error':'fetch_failed'}
        self.store.finish_tool(attempt,'complete' if result.get('ok') else 'unknown')
        self.audit.write('fetch_result',ok=bool(result.get('ok')),error=result.get('error',''))
        return result

    def reasoning_effort(self, stage='chat'):
        """Explicit per-stage reasoning level; empty means vendor default.

        GLM-5.3 cannot disable thinking, so this level is the only cost/latency
        control. Ordinary chat defaults to the low level; callers may override
        it in model.reasoning_effort without changing the request shape.
        """
        value = self.c['model'].get('reasoning_effort')
        if isinstance(value, dict):
            value = value.get(stage, value.get('default', ''))
        value = str(value or '').strip().lower()
        return value if value in ('minimal', 'low', 'medium', 'high', 'max') else ''

    def output_tokens(self, e, stage='chat', reply_kind=None):
        # Reuse known dialogue kind/stage; no extra classifier or keyword router.
        if reply_kind is None:
            if stage=='search_answer': reply_kind='knowledge'
            elif stage in ('task_ack','chat_style') or e.topic: reply_kind='chat'
            elif fp.SERIOUS.search(e.text): reply_kind='discussion'
            else: reply_kind='clarify'  # Unclassified first turn: ordinary Q&A allowance.
        out=self.c['model']['output_tokens_by_kind'][reply_kind]
        caps=self.capabilities_for_model()
        if caps.get('thinking')=='forced' or caps.get('default_thinking'):
            # Reasoning shares the completion allowance with the visible answer.
            # 2,048 is the trial floor from the audit, not a permanent 128K raise.
            out=max(out,2048)
        return reply_kind,out

    def capabilities_for_model(self):
        try:
            return provider_profiles.capabilities(
                provider_profiles.provider_for_base(self.c['model'].get('base_url',''))
                or str(self.c['model'].get('provider') or 'custom'),
                self.c['model'].get('name',''))
        except Exception:
            return {}

    def model_timeout(self):
        configured=float(self.c['model'].get('timeout_seconds') or 30)
        caps=self.capabilities_for_model()
        return max(configured,float(caps.get('timeout_seconds') or 0))

    def _model_call(self, e, messages, tools=None, stage='chat', reply_kind=None):
        e.model_failure_code = ''
        reply_kind,out=self.output_tokens(e,stage,reply_kind)
        special_search=(stage=='chat' and not getattr(e, 'group_history_request', None) and (
            research.search_request(str(getattr(e,'text','') or ''), self.self_address_names())
            or bool(getattr(e,'web_workflow_active',False))
            or getattr(e,'required_media_tool',None) in ('web_search','web_fetch')))
        # GLM-5.3 always spends output tokens on private reasoning. A search
        # turn that exhausts the ordinary 4096 budget never reaches web_search,
        # so this explicit service request gets the provider's 8192 allowance.
        if special_search:
            out=max(out,8192)
        messages=self.prepare_model_messages(e,messages,tools,stage)
        if messages is None: return None
        serialized = json.dumps(messages, ensure_ascii=False)
        serialized_tools = json.dumps(tools, ensure_ascii=False) if tools else ''
        tool_schema_bytes = len(serialized_tools.encode('utf-8'))
        bound = len(serialized.encode('utf-8')) + 512
        if tools:
            bound += tool_schema_bytes + 128
        image_bytes, image_digests = image_payload_stats(messages)
        input_tokens = estimate_model_input_tokens(messages, tool_schema_bytes) if image_digests else bound
        # A second, explicit ceiling in provider tokens. The byte bound above
        # protects the transport; this one keeps an oversized request from
        # relying on a provider-side rejection.
        context_estimate = input_tokens if image_digests else max(1, len(serialized)//2 + len(serialized_tools)//2)
        context_limit=int(self.c['model'].get('max_context_tokens') or 64000)
        media_workflow=bool(getattr(e,'media_workflow',False))
        if context_estimate>context_limit and not media_workflow:
            self.note('input_limit')
            self.audit.write('skip',reason='context_limit',context_estimate=context_estimate,context_limit=context_limit)
            self.trace(e,'blocked',reason='input_limit',context_estimate=context_estimate,context_limit=context_limit)
            return None
        if bound>self.payload_limit() and not media_workflow:
            self.note('input_limit')
            self.audit.write('skip',reason='input_limit',input_bound=bound)
            self.trace(e,'blocked',reason='input_limit',input_bound=bound,input_limit_bytes=self.payload_limit(),limits=self.store.remaining(self.c,self.clock()))
            self.trace(e,'proposed_input',input_bound=bound,messages=messages,tools=tools)
            return None
        for retry in range(self.c['errors']['max_429_retries'] + 1):
            if self.generation_block(e):
                return None
            if self.event_expired(e):
                self.note('stale_retry')
                return None
            if e.model_calls_remaining==0:
                self.note('model_call_limit')
                return None
            # The existing media allowance follows the wire size. The budget
            # and settlement use the separate input token reservation.
            reserve_config=self.c
            if media_workflow and bound>self.payload_limit():
                reserve_config=dict(self.c,model=dict(self.c['model'],max_payload_bytes=bound))
            if out>int(self.c['model']['max_output_tokens']):
                reserve_config=dict(reserve_config,model=dict(reserve_config['model'],max_output_tokens=out))
            attempt, reason, wait = self.store.reserve(reserve_config, bound, self.clock(),
                allow_immediate=(stage != 'chat'), output_bound=out, input_token_bound=input_tokens)
            if attempt is None:
                self.note(reason)
                limits = self.store.remaining(self.c, self.clock())
                self.trace(e,'blocked',reason=reason,limits=limits)
                if reason == 'budget_requests_or_tokens' and limits['day_tokens_remaining'] < input_tokens + out:
                    # Daily token quota is the binding constraint; hourly windows recover on their own.
                    self._notify_token_shortage(input_tokens + out)
                if reason in ('budget_requests_or_tokens', 'request_gap', 'search_quota'):
                    self.audit.write('throttled', reason=reason, retry_ms=int(wait * 1000))
                return None
            if e.model_calls_remaining>0: e.model_calls_remaining-=1
            if self.generation_block(e):
                with self.store.lock:
                    self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?", (attempt,))
                return None
            e.model_stage = stage
            e.model_call_index = getattr(e, 'model_call_index', 0) + 1
            e.model_started_at = self.clock()
            e.model_grace_seconds = max(
                float(self.c['behavior']['max_event_age_seconds']),
                self.model_timeout() + 15)
            self.audit.write('model_attempt', attempt=attempt, input_bound=bound, input_token_bound=input_tokens,
                             output_bound=out, reply_kind=reply_kind, retry=retry, stage=stage)
            try:
                model_started = time.perf_counter()
                request_model=self.model.snapshot() if callable(getattr(self.model,'snapshot',None)) else self.model
                sampling=self.c['model'].get('sampling') or {}
                # Output allowance is not a dialogue-intent classifier. A first
                # chat turn gets clarify's room, but ordinary chat's sampling.
                sampling_kind='chat' if stage=='chat' and reply_kind=='clarify' else reply_kind
                selected=sampling.get(sampling_kind,sampling.get('default')) if isinstance(sampling,dict) else None
                if isinstance(selected,dict):
                    request_model.sampling=selected
                request_model.require_media_lookup=bool(getattr(e,'media_lookup_required',False) and e.model_call_index==1
                    and tools and all(t.get('function',{}).get('name') in ('list_chat_stickers','read_chat_sticker') for t in tools))
                request_model.required_media_tool=getattr(e,'required_media_tool',None)
                request_model.tool_schema_bytes=tool_schema_bytes
                request_model.image_bytes,request_model.image_digests=image_bytes,image_digests
                request_model.purpose=stage
                request_model.turn_id=e.record_id
                request_model.request_id=str(e.record_id)+':'+str(e.model_call_index)
                request_model.attempt_no=retry+1
                request_model.retry_reason=str(getattr(e,'retry_reason','') or ('429_retry' if retry else ''))
                request_model.reasoning_effort=self.reasoning_effort(stage)
                tool_names=[t.get('function',{}).get('name','') for t in (tools or []) if isinstance(t,dict)]
                self.trace(e,'model_input',stage=stage,messages=messages,tools=tools,tool_names=tool_names,
                    tool_choice=request_model.required_media_tool or ('required' if request_model.require_media_lookup else 'auto'),
                    input_byte_bound=bound,input_token_bound=input_tokens,output_token_limit=out,reply_kind=reply_kind,
                    request_id=str(e.record_id)+':'+str(e.model_call_index),
                    prompt_blocks=getattr(e,'prompt_blocks',[]),
                    static_prefix_chars=getattr(e,'prompt_static_prefix_chars',0),
                    context_messages=getattr(e,'prompt_context_messages',0),
                    context_chars=getattr(e,'prompt_context_chars',0),
                    tool_schema_bytes=request_model.tool_schema_bytes,
                    image_bytes=request_model.image_bytes,
                    image_digests=request_model.image_digests,
                    retry_reason=getattr(e,'retry_reason',''))
                if self.generation_block(e):
                    with self.store.lock:
                        self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?", (attempt,))
                    return None
                request_model.request_guard = lambda: self.generation_block(e)
                request_model._abort_register = lambda cb: setattr(e, '_abort_http', cb)
                request_model.request_record_id=e.record_id
                request_model.last_budget_reservation_id=None
                request_model.request_started_hook=lambda rid:self.trace(e,'model_request_started',stage=stage,budget_reservation_id=rid)
                try:
                    text, usage, metrics, calls = request_model.complete(
                        messages, tools, max_output_tokens=out)
                finally:
                    e._abort_http = None
                usage = normalized_usage(usage)
                finish_reason = metrics.get('finish_reason')
                complete = finish_reason == ('tool_calls' if calls else 'stop')
                status = 'complete' if complete else ('truncated' if finish_reason == 'length' else 'incomplete')
                step_elapsed = (time.perf_counter() - model_started) * 1000
                incomplete_err = '' if complete else ('output_truncated' if finish_reason == 'length' else 'model_finish_invalid')
                self._append_thought_step(e, dict(
                    kind='model',
                    stage=stage,
                    model=str(self.c['model'].get('name', '') or ''),
                    finish_reason=finish_reason or '',
                    elapsed_ms=step_elapsed,
                    usage=usage,
                    reasoning_content=str(metrics.get('reasoning_content') or ''),
                    output=str(text or ''),
                    tool_calls=calls or [],
                    error=incomplete_err,
                ))
                usage_view = model_client.usage_fields(usage)
                self.trace(e,'model_result',stage=stage,usage=usage,tool_calls=calls,answer=text,finish_reason=finish_reason,budget_reservation_id=getattr(request_model,'last_budget_reservation_id',None),
                           elapsed_ms=(time.perf_counter()-model_started)*1000,
                           usage_state=usage_view['state'],usage_coverage=usage_view['coverage'],
                           cached_tokens=usage_view['cached_tokens'],reasoning_tokens=usage_view['reasoning_tokens'],
                           request=metrics.get('request_meta'),
                           transport={k:metrics.get(k) for k in ('http_status','stream','sse_done','sse_deltas','content_chars','visible_chars','hidden_chars','reasoning_chars','payload_fields','message_fields','response_format','tool_choice_mode','dropped_fields') if k in metrics})
                if not self.store.finish(self.c, attempt, usage, status):
                    self.audit.write('circuit', reason=self.store.get('circuit'))
                    return None
                usage_in = usage.get('prompt_tokens') if isinstance(usage, dict) else None
                usage_out = usage.get('completion_tokens') if isinstance(usage, dict) else None
                if not complete:
                    code = 'output_truncated' if finish_reason == 'length' else 'model_finish_invalid'
                    self.note(code)
                    self.audit.write('model_incomplete', attempt=attempt, stage=stage, reason=code,
                                     input_tokens=usage_in, output_tokens=usage_out)
                    self.trace(e,'model_incomplete',reason=code)
                    # Keep actual usage, never execute partial tool arguments or retry this result.
                    return {'text':'','attempt':attempt,'calls':[],'incomplete':code}
                self.store.set('consecutive_errors', 0)
                self.audit.write('model_complete', stage=stage, attempt=attempt,
                                 input_tokens=usage_in, output_tokens=usage_out,
                                 cached_tokens=usage_view['cached_tokens'],
                                 cache_miss_tokens=usage_view.get('cache_miss_tokens'),
                                 reasoning_tokens=usage_view['reasoning_tokens'], **metrics)
                if not calls and finish_reason == 'stop' and not str(text or '').strip():
                    # The provider finished a turn with whitespace only. That is a
                    # provider-side blank answer, not a malformed JSON reply, so the
                    # same turn gets exactly one repair request (see below). No tool
                    # is executed on the model's behalf and no QQ message is replayed.
                    self.audit.write('model_blank', attempt=attempt, stage=stage,
                                     content_chars=len(text or ''),
                                     http_status=metrics.get('http_status'),
                                     response_format=metrics.get('response_format'),
                                     approach='one_bounded_repair')
                    repaired = self._model_blank_repair(e, messages, tools, stage, reply_kind, out, bound)
                    if repaired:
                        text, usage, metrics = repaired['text'], repaired['usage'], repaired['metrics']
                        calls, attempt = repaired['calls'], repaired['attempt']
                        finish_reason = repaired['finish_reason']
                visible=[]
                for message in messages[2:]:
                    with contextlib.suppress(ValueError,TypeError,KeyError):
                        value=json.loads(message['content'])
                        if isinstance(value,dict): visible.extend(value.get('web_evidence',[]))
                return {'text': text, 'attempt': attempt, 'calls': calls,'visible_evidence':visible,'metrics':metrics}
            except ModelFailure as ex:
                if self.generation_block(e) in ('superseded_by_sender', 'generation_invalidated'):
                    with self.store.lock:
                        self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?", (attempt,))
                    self._append_thought_step(e, dict(kind='model', stage=stage, model=str(self.c['model'].get('name', '') or ''), elapsed_ms=(time.perf_counter()-model_started)*1000, error=str(self.generation_block(e)), reasoning_content=getattr(request_model, 'last_reasoning_text', '')))
                    self.note(self.generation_block(e))
                    return None
                if ex.kind in ('budget_exceeded','budget_unavailable'):
                    with self.store.lock:self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?",(attempt,))
                    self._append_thought_step(e, dict(kind='decision', stage=stage, stage_label='预算/额度拦截', note=ex.kind))
                    if ex.kind=='budget_exceeded':self._notify_token_shortage(input_tokens+out,e)
                    self.note(ex.kind);return None
                if ex.kind.startswith('pre_request_blocked:'):
                    with self.store.lock:
                        self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?",(attempt,))
                    self._append_thought_step(e, dict(kind='decision', stage=stage, stage_label='请求前守卫拦截', note=ex.kind))
                    self.note(ex.kind.split(':',1)[1])
                    return None
                self._append_thought_step(e, dict(
                    kind='model', stage=stage, model=str(self.c['model'].get('name', '') or ''),
                    elapsed_ms=(time.perf_counter()-model_started)*1000, error=ex.kind,
                    reasoning_content=getattr(request_model, 'last_reasoning_text', ''),
                ))
                if ex.kind=='reasoning_only' and special_search and not getattr(e,'reasoning_repair_used',False):
                    # One bounded retry for the explicit search turn: same user
                    # request, but told to stop thinking and call web_search or
                    # emit the final JSON. The provider still bills the thinking.
                    e.reasoning_repair_used=True
                    self.store.failed(attempt)
                    self.trace(e,'model_failure',reason=ex.kind,stage=stage,reasoning_repair=True)
                    repaired=self._model_blank_repair(e,messages,tools,stage,reply_kind,out,bound,
                                                      repair_reason='reasoning_only')
                    if repaired:return repaired
                    return None
                self.store.failed(attempt)
                self.error(ex.kind)
                self.trace(e,'model_failure',reason=ex.kind,stage=stage,elapsed_ms=(time.perf_counter()-model_started)*1000)
                if ex.kind != '429' or retry >= self.c['errors']['max_429_retries'] or self.store.blocked():
                    return None
                cap = self.c['errors']['backoff_cap_seconds']
                delay = max(self.c['behavior']['request_gap_seconds'], min(cap, self.c['errors']['backoff_base_seconds'] * 2 ** retry), ex.retry_after)
                if not math.isfinite(delay) or delay > cap:
                    self.note('retry_after_too_long')
                    return None
                if self.sleeper(delay):
                    return None
            except Exception as exc:
                # Never serialize exception text: an SDK/URL may contain credentials.
                self._append_thought_step(e, dict(kind='model', stage=stage, model=str(self.c['model'].get('name', '') or ''), elapsed_ms=(time.perf_counter()-model_started)*1000, error=type(exc).__name__, reasoning_content=getattr(request_model, 'last_reasoning_text', '')))
                if self.generation_block(e) in ('superseded_by_sender', 'generation_invalidated'):
                    with self.store.lock:
                        self.store.db.execute("UPDATE attempts SET status='cancelled',tokens=0,cost_micro=0 WHERE id=?", (attempt,))
                    self.note(self.generation_block(e))
                    return None
                self.store.failed(attempt)
                self.error('internal_model_error')
                self.trace(e,'model_failure',reason='internal_model_error',exception_type=type(exc).__name__)
                return None
        return None

    def _model_blank_repair(self, e, messages, tools, stage, reply_kind, out, bound, *, repair_reason='blank'):
        """One bounded second request for a whitespace-only completion.

        Transport-level repair for the same user turn: JSON mode is dropped
        because the protocol text already asks for JSON and the reply parser
        accepts fences; the model is told the previous turn had no content.
        Tools stay offered but are never executed here, so the caller keeps its
        normal tool loop. Budget, pause, revocation and expiry checks all still
        decide, and the extra request is metered like any other.
        """
        if self.generation_block(e) or self.event_expired(e):
            return None
        if repair_reason=='reasoning_only':
            required_tool = getattr(e, 'required_media_tool', None) or (
                'web_fetch' if getattr(e, 'web_workflow_active', False) else 'web_search')
            note={'role':'user','content':f'上一次只输出了内部推理，没有可见答复。现在直接调用 {required_tool}，不要继续写推理，不要输出普通回答。'}
        else:
            note={'role': 'user', 'content': '上一次回复只有空白字符，没有可解析的内容。按同一协议重新输出完整 JSON；已完成或已失败的任务不要重复调用工具。'}
        repair = list(messages) + [note]
        repair_bound = bound + len(json.dumps(note, ensure_ascii=False).encode()) + 16
        tool_schema_bytes = len(json.dumps(tools, ensure_ascii=False).encode()) if tools else 0
        image_bytes, image_digests = image_payload_stats(repair)
        input_tokens = estimate_model_input_tokens(repair, tool_schema_bytes) if image_digests else repair_bound
        try:
            model = self.model.snapshot() if callable(getattr(self.model, 'snapshot', None)) else self.model
        except Exception as exc:
            self.trace(e, 'model_blank_repair', state='snapshot_failed', exception_type=type(exc).__name__)
            return None
        try:
            # Isolate the client config so dropping JSON mode never mutates the
            # controller's own settings for later requests.
            model.c = dict(model.c, model=dict(model.c['model']))
            model.c['model'].pop('response_format', None)
        except (AttributeError, KeyError, TypeError):
            pass
        first_call = getattr(e, 'model_call_index', 0) == 1
        # The blank turn produced no usable content, so this re-asks that turn
        # instead of adding a round: the round counter is not charged twice.
        # Same turn, so the per-message gap does not apply; every quota, pause,
        # cost and revocation check inside reserve() still decides.
        repair_config=self.c
        if getattr(e, 'media_workflow', False) and repair_bound > self.payload_limit():
            repair_config=dict(repair_config,model=dict(repair_config['model'],max_payload_bytes=repair_bound))
        if out>int(self.c['model']['max_output_tokens']):
            repair_config=dict(repair_config,model=dict(repair_config['model'],max_output_tokens=out))
        attempt, reason, _wait = self.store.reserve(repair_config, repair_bound, self.clock(),
            allow_immediate=True, output_bound=out, input_token_bound=input_tokens)
        if attempt is None:
            self.note(reason)
            self.trace(e, 'model_blank_repair', state='blocked', reason=reason)
            return None
        if e.model_calls_remaining > 0:
            e.model_calls_remaining -= 1
        e.model_stage = stage
        e.model_call_index = getattr(e, 'model_call_index', 0) + 1
        e.model_started_at = self.clock()
        e.model_grace_seconds = max(
            float(self.c['behavior']['max_event_age_seconds']),
            self.model_timeout() + 15)
        self.audit.write('model_attempt', attempt=attempt, input_bound=repair_bound, input_token_bound=input_tokens, output_bound=out,
                         reply_kind=reply_kind, retry=0, stage=stage, blank_repair=True,
                         repair_reason=repair_reason)
        model.request_guard = lambda: self.generation_block(e)
        model.request_record_id = e.record_id
        model.last_budget_reservation_id = None
        model.request_started_hook = lambda rid: self.trace(e, 'model_request_started', stage=stage, budget_reservation_id=rid)
        model.require_media_lookup = bool(getattr(e, 'media_lookup_required', False) and first_call
                                          and tools and all(t.get('function', {}).get('name') in ('list_chat_stickers', 'read_chat_sticker') for t in tools))
        model.required_media_tool = getattr(e, 'required_media_tool', None)
        model.purpose = stage
        model.turn_id = e.record_id
        model.request_id = str(e.record_id) + ':' + str(e.model_call_index)
        model.attempt_no = 1
        model.retry_reason = 'blank_repair'
        model.tool_schema_bytes = tool_schema_bytes
        model.image_bytes, model.image_digests = image_bytes, image_digests
        model.reasoning_effort = self.reasoning_effort(stage)
        tool_names = [t.get('function', {}).get('name', '') for t in (tools or []) if isinstance(t, dict)]
        self.trace(e, 'model_input', stage=stage, messages=repair, tools=tools, tool_names=tool_names,
                   tool_choice=model.required_media_tool or ('required' if model.require_media_lookup else 'auto'),
                   input_byte_bound=repair_bound, input_token_bound=input_tokens, output_token_limit=out, reply_kind=reply_kind, blank_repair=True,
                   prompt_blocks=getattr(e, 'prompt_blocks', []),
                   tool_schema_bytes=model.tool_schema_bytes,
                   image_bytes=model.image_bytes, image_digests=model.image_digests)
        started = time.perf_counter()
        try:
            text, usage, metrics, calls = model.complete(repair, tools, max_output_tokens=out)
        except ModelFailure as ex:
            self._append_thought_step(e, dict(
                kind='model',
                stage='reasoning_only' if repair_reason == 'reasoning_only' else 'blank_repair',
                model=str(self.c['model'].get('name', '') or ''),
                elapsed_ms=(time.perf_counter() - started) * 1000,
                error=ex.kind,
                repair_reason=repair_reason,
                reasoning_content=getattr(model, 'last_reasoning_text', ''),
            ))
            self.store.failed(attempt)
            self.error(ex.kind)
            self.trace(e, 'model_failure', reason=ex.kind, stage=stage, blank_repair=True)
            return None
        except Exception as exc:
            # Never serialize exception text: it may carry credentials or a URL.
            self._append_thought_step(e, dict(
                kind='model',
                stage='reasoning_only' if repair_reason == 'reasoning_only' else 'blank_repair',
                model=str(self.c['model'].get('name', '') or ''),
                elapsed_ms=(time.perf_counter() - started) * 1000,
                error=type(exc).__name__,
                repair_reason=repair_reason,
                reasoning_content=getattr(model, 'last_reasoning_text', ''),
            ))
            self.store.failed(attempt)
            self.error('internal_model_error')
            self.trace(e, 'model_failure', reason='internal_model_error', exception_type=type(exc).__name__, blank_repair=True)
            return None
        finish_reason = metrics.get('finish_reason')
        complete = finish_reason == ('tool_calls' if calls else 'stop')
        self._append_thought_step(e, dict(
            kind='model',
            stage='reasoning_only' if repair_reason == 'reasoning_only' else 'blank_repair',
            model=str(self.c['model'].get('name', '') or ''),
            finish_reason=finish_reason or '',
            elapsed_ms=(time.perf_counter() - started) * 1000,
            usage=usage or {},
            reasoning_content=str(metrics.get('reasoning_content') or ''),
            output=str(text or ''),
            tool_calls=calls or [],
            repair_reason=repair_reason,
            error='' if complete else ('output_truncated' if finish_reason == 'length' else 'model_finish_invalid'),
        ))
        status = 'complete' if complete else ('truncated' if finish_reason == 'length' else 'incomplete')
        self.trace(e, 'model_result', stage=stage, usage=usage, tool_calls=calls, answer=text,
                   finish_reason=finish_reason, budget_reservation_id=getattr(model, 'last_budget_reservation_id', None),
                   elapsed_ms=(time.perf_counter() - started) * 1000, blank_repair=True)
        if not self.store.finish(self.c, attempt, usage, status):
            self.audit.write('circuit', reason=self.store.get('circuit'))
            return None
        usage_in = usage.get('prompt_tokens') if isinstance(usage, dict) else None
        usage_out = usage.get('completion_tokens') if isinstance(usage, dict) else None
        if not complete:
            self.audit.write('model_incomplete', attempt=attempt, stage=stage, reason='blank_repair_incomplete',
                             input_tokens=usage_in, output_tokens=usage_out)
            return None
        self.audit.write('model_complete', stage=stage, attempt=attempt, input_tokens=usage_in,
                         output_tokens=usage_out, blank_repair=True, **metrics)
        self.trace(e, 'model_blank_repair', state='answered' if str(text or '').strip() else 'blank_again',
                   content_chars=len(text or ''), visible_chars=len(str(text or '').strip()),
                   repair_reason=repair_reason)
        return {'text': text, 'usage': usage, 'metrics': metrics, 'calls': calls,
                'attempt': attempt, 'finish_reason': finish_reason}

    def format_reply(self, e, result, body=None):
        try:
            return research.format_reply(self.c,e,result,body)
        except research.ReplyLimitError as ex:
            e.reply_origin = 'local_error'
            self.note(ex.code)
            self.trace(e,'reply_rejected',reason=ex.code,body_chars=len(body if body is not None else result['text']),
                       source_chars=len('\n'.join(result.get('links',[]))))
            return research.error_text(ex.code)

    def _reply(self, e):
        try:
            return self._reply_body(e)
        finally:
            self._flush_thought_trace(e)

    def _bind_research_clients(self, e):
        conv_id = ('qq:private:' + e.group.split(':', 1)[1] if str(e.group).startswith('private:')
                   else 'qq:group:' + str(e.group))
        snapshot = getattr(type(self.searcher), 'snapshot', None)
        e.searcher_snapshot = snapshot(self.searcher) if callable(snapshot) else self.searcher
        e.search_available = bool(e.searcher_snapshot and self.c['search']['enabled'])
        search_block = ''
        if e.search_available and isinstance(e.searcher_snapshot, ManagedSearchClient):
            search_block = e.searcher_snapshot.blocked_reason(conv_id)
            e.search_available = not bool(search_block)
        fetch_snapshot = getattr(type(self.searcher), 'fetch_snapshot', None)
        if callable(fetch_snapshot):
            e.fetcher_snapshot = fetch_snapshot(self.searcher)
            e.fetch_available = bool(e.fetcher_snapshot and self.c['search']['enabled'])
            e.fetch_block = ''
            if e.fetch_available and isinstance(e.fetcher_snapshot, ManagedSearchClient):
                e.fetch_block = e.fetcher_snapshot.blocked_reason(conv_id)
                e.fetch_available = not bool(e.fetch_block)
        else:
            e.fetcher_snapshot = e.searcher_snapshot
            e.fetch_available = e.search_available
            e.fetch_block = search_block
        return search_block

    def _reply_body(self, e):
        if self.c['mode'] != 'live' or self.store.blocked() or self.stopping.is_set():
            return
        if self.clock() - e.received > self.c['behavior']['max_event_age_seconds']:
            self.note('stale_queue')
            return
        gh, uh = digest(e.group), digest(e.group + ':' + e.user)
        reason, wait = self.store.send_block(self.c, gh, uh, not e.direct, self.clock())
        if reason:
            if (e.direct or e.bypass_probability) and 0<wait<=self.c['behavior']['max_wait_seconds'] and self.clock()-e.at+wait<=self.c['behavior']['max_event_age_seconds']:
                with self.ready:
                    if e.group not in self.pending:
                        self.pending[e.group] = (e, self.clock() + wait)
                        self.ready.notify()
            self.note(reason)
            return
        if e.topic and not self.behavior.topic_allowed(e.group):
            return
        if self.capabilities:
            self._flush_observe()
        if self.capabilities and ((self.capabilities.memory_command(e) if callable(getattr(self.capabilities,'memory_command',None)) else self.capabilities.remember_text(e)) or getattr(self.capabilities,'memory_intent',lambda e:False)(e)):
            # An explicit user save is a local operation. Do not ask a model
            # to decide whether to call the save tool or claim it remembered.
            self.messages(e)  # Reuse the existing driver-owner admission.
            try:
                saved, _ = self.capabilities.execute(e, 'remember_chat_fact', {})
                if saved.get('saved') is not True:
                    raise ValueError('memory_not_saved')
                self.trace(e, 'memory_saved', stage='memory_action', state='saved')
                result = dict(text=saved.get('message','已保存到当前来源的长期记忆；可以在记忆管理中查看、修改或清空。'),
                              attempt=None, kind='chat', reply_origin='local_action')
            except (ValueError, OSError, sqlite3.Error):
                self.trace(e, 'memory_save_failed', stage='memory_action', reason='memory_write_unavailable')
                result = dict(text='这次未改变长期记忆。请检查记忆开关与权限；纠正或忘记需匹配唯一条目，可在记忆页选择，或使用“纠正记忆：新内容”“忘记记忆：关键词”。',
                              attempt=None, kind='chat', reply_origin='local_error')
            links, searched, search = [], False, None
        elif self.capabilities and getattr(self.capabilities,'media_command',lambda e:None)(e):
            # Explicit native commands need owner admission, not a model prompt,
            # memory retrieval, unrelated image decoding or favorite prefetch.
            self.admit_driver_action(e)
            self._bind_gateway_event(e, defer=True)
            command=self.capabilities.media_command(e)
            try:
                if command['action']=='collect':self.capabilities.image_context(e)
                text=self.capabilities.perform_media_command(e,command)
                result=dict(text=text,attempt=None,kind='chat',reply_origin='local_action')
            except (ValueError,OSError,sqlite3.Error) as exc:
                from chatlocal.media_errors import diagnostic
                detail=diagnostic(exc)
                self.trace(e,'media_action_failed',exception_type=type(exc).__name__,code=detail['code'],diagnostic=detail)
                message=str(exc) if isinstance(exc,ValueError) and str(exc).startswith(('海报未完成：','请把一张图片','当前本地表情目录','QQ未确认发送','这张原件已在本地')) else '图片操作未完成，请检查图片、存储权限与QQ连接。'
                result=dict(text=message,attempt=None,kind='chat',reply_origin='local_error')
            links,searched,search=[],False,None
        elif e.local_sticker:
            reason = self.readiness()
            if reason:
                self.note(reason)
                return
            if not self.stickers or not self.stickers.find(e.local_sticker):
                self.note('meme_sticker_missing')
                self.audit.write('skip', reason='meme_sticker_missing')
                if not self.closure:return
                result=dict(text='我在，这次没有找到可用的表情。',attempt=None,reply_origin='local_fallback')
                self.closure.update(e.record_id,fallback_reason='meme_sticker_missing')
                links,searched,search=[],False,None
            else:
                # The requested existing image needs no model call.
                result, links, searched, search = {'text': '[表情:' + e.local_sticker + ']', 'attempt': None}, [], False, None
        else:
            search_block = self._bind_research_clients(e)
            history_request = getattr(self.capabilities, 'group_history_request', None)
            e.group_history_request = history_request(e) if callable(history_request) else None
            if (not e.group_history_request and not e.search_available
                    and research.search_request(e.text, self.self_address_names())
                    and not (e.fetch_available and research.public_links(e.text))):
                code = 'blocked:'+search_block if search_block else 'search_disabled'
                self.trace(e, 'web_answer', outcome='unavailable', code=code, reply_origin='local_error')
                result = dict(text=research.error_text(code), attempt=None, links=[], searched=False, reply_origin='local_error')
            else:
                messages,_=self.messages(e)
                self._bind_gateway_event(e, defer=True)
                self.trace(e,'trigger',reason=e.trigger or ('quiet_topic' if e.topic else 'direct'))
                group_history = getattr(e, 'group_history_evidence', None)
                if group_history is not None and not group_history['returned']:
                    text = ('这次暂时读不到本群的本地聊天记录。' if group_history.get('unavailable')
                            else '我翻了本群的本地聊天记录，这次没找到能确认这件事的内容。')
                    result = dict(text=text, attempt=None, kind='discussion', links=[],
                                  searched=False, reply_origin='local_action')
                else:
                    result=research.Dialogue(self,e,messages).run()
            if self.generation_block(e): return
            if result and result.get('kind')=='task':
                is_local_task = (
                    e.text.strip().startswith('/任务 ')
                    or fp.natural_intent(
                        e, list(self.history[e.group])[:-1],
                        self.c['bot_qq'], self.c['admin']['admin_qq'],
                        name=self.persona_display_name()) == 'task'
                )
                if is_local_task:
                    self.route_group_task(e,selected_task=True)
                    return
                if not result.get('searched') and (
                        research.search_request(e.text, self.self_address_names())
                        or getattr(e, 'web_workflow_active', False)):
                    result = dict(
                        text=research.user_error_text('not_searched'),
                        attempt=result.get('attempt'), kind='chat', links=[],
                        searched=False, reply_origin='local_error')
                else:
                    result['kind'] = 'chat'
            links=result.get('links',[]) if result else []
            searched=result.get('searched',False) if result else False
            search=None
        if e.superseded:return
        native=getattr(e,'native_media_outcome',None)
        if native and (native['state']=='UNKNOWN' or result is None or result.get('kind')=='silent' or not result.get('text','').strip()):
            e.delivery_state='unknown' if native['state']=='UNKNOWN' else 'sent'
            e.delivery_reason='native_sticker'
            if self.closure:self.closure.update(e.record_id,state=e.delivery_state,reason='native_sticker',media_receipt=native)
            return
        if result and (result.get('reaction_done') or getattr(e,'reaction_done',False) or getattr(e,'recall_done',False)) and not result.get('text','').strip():
            e.delivery_state = 'sent'
            e.delivery_reason = 'l1_reaction'
            if self.closure:
                self.closure.update(e.record_id, state='sent', reason='l1_reaction')
            return
        if self.closure and (result is None or result.get('kind')=='silent' or not result.get('text','').strip()):
            if self.generation_block(e):return
            # A model-chosen silence is an answer: do not replace it with a
            # canned line. The same applies to local gates and budget blocks.
            reason=silent_reason(result,getattr(e,'last_reason',''))
            if reason:
                if reason == 'model_silent':
                    self._heartflow().record_skip(e, 'model_silent')
                e.delivery_state='blocked';e.delivery_reason=reason;self.note(reason);return
            balance=self.closure.ledger.status()['remaining_tokens']
            if balance is None or balance<=0:
                if balance==0:self._notify_token_shortage(1,e)
                reason_b='budget_unavailable' if balance is None else 'budget_exceeded'
                e.delivery_state='blocked';e.delivery_reason=reason_b
                self.note(reason_b);return
            result=dict(text='我在，刚才没有得到可用的回应。',attempt=None,kind='chat',reply_origin='local_fallback')
            self.closure.update(e.record_id,fallback_reason=getattr(e,'last_reason','') or 'empty_or_silent')
        if result is None:return
        e.reply_origin = result.get('reply_origin', 'model')
        raw_text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', result['text']).strip()
        if fp.COMMAND_CHATTER.search(raw_text):
            # Never expose or confirm admin-command, permission or session-receipt
            # internals, even if the model repeats another bot's wording.
            e.delivery_state = 'blocked'
            e.delivery_reason = 'command_chatter_reply'
            self.note('command_chatter_reply')
            if self.closure:
                self.closure.update(e.record_id, state='blocked', reason='command_chatter_reply')
            return
        sticker = None
        for pattern in (
            r'\[表情[:：]([^\]]{1,24})\]',
            r'\[发图[:：]([^\]]{1,24})\]',
            r'[（(]发图[:：]([^）)]{1,24})[）)]',
            r'【发图[:：]([^】]{1,24})】',
            r'\[发[^\]]{0,16}[“"]([^”"]{1,24})[”"][^\]]{0,12}\]',
        ):
            match = re.search(pattern, raw_text)
            if match:
                sticker = match.group(1).strip()
                raw_text = re.sub(pattern, ' ', raw_text).strip()
                found_item = self.stickers.find(sticker) if self.stickers else None
                self._append_thought_step(e, dict(
                    kind='tool', tool='inline_sticker_tag', implicit=True,
                    arguments=dict(tag=sticker),
                    ok=bool(found_item),
                    error='' if found_item else 'sticker_not_found',
                    result=dict(found=bool(found_item), url=(found_item or {}).get('url', '')),
                ))
                break
        text = self.format_reply(e,result,raw_text)
        if not text:
            if sticker and self.stickers and self.stickers.find(sticker):
                text = ''
            else:
                if sticker:
                    self.audit.write('sticker_skipped', reason='unknown_tag', tag=sticker[:24])
                    self.note('sticker_not_found')
                else:
                    self.note('empty_reply')
                if self.closure and not self.generation_block(e):
                    text='我在，这次没有找到可用的表情。';sticker=None
                    self.closure.update(e.record_id,fallback_reason='unavailable_sticker')
                else:return
        e.response_text=text
        # Recheck on dispatch: pause/stop/circuit, quota, queue age and actual account status.
        if self.generation_block(e):
            return
        if self.store.send_allowed(self.c, gh, uh, not e.direct, self.clock()):
            return
        if e.local_sticker and self.readiness():
            self.note(self.readiness())
            return
        if result.get('forward') and not e.group.startswith('private:') and hasattr(self.sender, 'send_forward'):
            self._bind_gateway_event(e, defer=True)
            chunks = [c.strip() for c in re.split(r'\n{2,}|\n(?=\d+[.、])', text) if c.strip()]
            if not chunks:
                chunks = [text]
            bot_qq = str(self.c.get('bot_qq') or '')
            bot_name = self.persona_display_name()
            nodes = [{'type': 'node', 'data': {'user_id': bot_qq, 'nickname': bot_name, 'content': c[:600]}} for c in chunks[:15]]
            if not self._start_reply_dispatch(e):
                return
            try:
                fwd_res = self.sender.send_forward(e.group, nodes)
                if isinstance(fwd_res, dict) and fwd_res.get('state') in ('SUCCEEDED', 'UNKNOWN'):
                    e.delivery_state = 'sent' if fwd_res['state'] == 'SUCCEEDED' else 'unknown'
                    e.delivery_reason = 'forward_msg'
                    if e.delivery_state == 'sent' and fwd_res.get('message_id') and result.get('web_followup_evidence'):
                        self._append_delivered_reply(e, fwd_res['message_id'], '[合并转发]',
                                                     evidence=result['web_followup_evidence'])
                    self.trace(e, 'sent', kind='forward', nodes=len(nodes), state=fwd_res['state'])
                    if self.closure:
                        self.closure.update(e.record_id, state=e.delivery_state, reason='forward_msg')
                    return
            except Exception:
                pass
        parts = research.split_chat_reply(self.c, e, result, text, sticker) if text else ['']
        after_count = 0
        if not e.group.startswith('private:'):
            with self.mutex:
                hist_list = list(self.history.get(e.group, ()))
            for idx_h, ev_h in enumerate(hist_list):
                if str(getattr(ev_h, 'mid', '')) == str(e.mid):
                    after_count = len(hist_list) - idx_h - 1
                    break
        mention_ids = self.native_mention_ids(e)
        sid = None
        sent_parts = 0
        delivered_parts = []
        reply_events = []
        e.delivery_segments=[]
        defer_driver_completion=bool(len(parts)>1 and isinstance(self.sender,GatewayTransport) and self.p203 and getattr(e,'driver_action',None))
        if isinstance(self.sender,GatewayTransport):
            self._bind_gateway_event(e, defer=defer_driver_completion)
            self.sender._event_context.defer_driver_completion=defer_driver_completion
        if self.closure:self.closure.update(e.record_id,response=text)
        last_mid = None
        started = time.perf_counter()
        try:
            self.trace(e, 'send_attempt')
            self._bind_gateway_event(e, defer=defer_driver_completion)
            self.sender.verify_identity()
            preflight_ms = (time.perf_counter() - started) * 1000
            if self.generation_block(e):
                return
            if not self._start_reply_dispatch(e):
                return
            topic_id = None
            if e.topic:
                with self.store.lock:
                    topic_id = self.store.db.execute("INSERT INTO topic_sends(group_hash,at,status) VALUES (?,?,'pending')", (gh, self.clock())).lastrowid
            send_ms = 0.0
            for index, part in enumerate(parts):
                if index:
                    base=float(self.c['behavior']['segment_delay_seconds'])
                    delay=base
                    if base>0:
                        # People do not type the next bubble after a fixed 1.5s.
                        # Scale with the text already written, then jitter.
                        delay=min(3.5,max(.6,base*.35+len(part)*.05))+random.uniform(0,.7)
                    if self.sleeper(delay):
                        self.audit.write('reply_segment_skipped', reason='stopped', sent_parts=sent_parts, total_parts=len(parts))
                        break
                    reason = self.generation_block(e)
                    if sent_parts > 0 and reason == 'superseded_by_sender':
                        reason = ''
                    if reason:
                        self.audit.write('reply_segment_skipped', reason=reason, sent_parts=sent_parts, total_parts=len(parts))
                        break
                sid = self.store.new_send(gh, uh, not e.direct, self.clock())
                send_at = time.perf_counter()
                item = self.stickers.find(sticker) if (index == 0 and sticker and self.stickers) else None
                if item is not None and hasattr(self.sender, 'send_image'):
                    try:
                        mid = self.sender.send_with_image(e.group, part, item['url']) if part else self.sender.send_image(e.group, item['url'])
                    except OneBotRejected:
                        self.audit.write('sticker_failed', reason='image_send', detail='filtered')
                        try:
                            self.stickers.refresh()
                            if self.stopping.is_set() or self.store.blocked() or e.generation_epoch != self.generation_epoch:
                                self.store.send_failed(sid)
                                return
                            item = self.stickers.find(sticker)
                            if item:
                                mid = self.sender.send_with_image(e.group, part, item['url']) if part else self.sender.send_image(e.group, item['url'])
                            elif part:
                                mid = self.sender.send(e.group, part)
                            else:
                                self.store.send_failed(sid)
                                self.note('sticker_failed')
                                return
                        except OneBotRejected:
                            self.audit.write('sticker_failed', reason='retry_failed', detail='filtered')
                            if self.stopping.is_set() or self.store.blocked() or e.generation_epoch != self.generation_epoch:
                                self.store.send_failed(sid)
                                return
                            if part:
                                mid = self.sender.send(e.group, part)
                            else:
                                self.store.send_failed(sid)
                                self.note('sticker_failed')
                                return
                else:
                    if index == 0 and sticker and not item:
                        self.audit.write('sticker_skipped', reason='unknown_tag', tag=sticker[:24])
                    # A poke notice has an internal event key, never a QQ message ID.
                    quoted = (index == 0 and hasattr(self.sender, 'send_reply') and not e.topic
                              and not e.mid.startswith('poke:')
                              and (not self.c['behavior'].get('_natural_segment_replies')
                                   or bool(e.reply_ids) or after_count >= 2))
                    first_mentions = () if (quoted or index != 0) else mention_ids
                    if e.group.startswith('private:'):
                        mid = self.sender.send_private_text(e.user, part)
                    elif quoted:
                        mid = (self.sender.send_reply(e.group, part, e.mid,
                                                      mention_user_ids=first_mentions)
                               if first_mentions else
                               self.sender.send_reply(e.group, part, e.mid))
                    elif first_mentions and hasattr(self.sender, 'send_mention'):
                        mid = self.sender.send_mention(e.group, part, first_mentions)
                    else:
                        mid = self.sender.send(e.group, part)
                send_ms += (time.perf_counter() - send_at) * 1000
                e.delivery_segments.append(dict(index=index,text=part,sticker=sticker if index==0 else None,message_id=str(mid),state='sent'))
                if self.closure:self.closure.update(e.record_id,segments=e.delivery_segments)
                self.store.sent(sid, mid)
                delivered_parts.append((mid,part))
                last_mid = mid
                sent_parts += 1
                if topic_id is not None:
                    with self.store.lock:
                        self.store.db.execute("UPDATE topic_sends SET status='sent' WHERE id=?", (topic_id,))
                    topic_id = None
                reply_events.append(self._append_delivered_reply(
                    e, mid, part or ('[表情:' + sticker + ']' if sticker else ''), first=index == 0))
            e.delivery_state='sent' if sent_parts==len(parts) else 'partial' if sent_parts else 'cancelled'
            e.delivery_reason='' if e.delivery_state=='sent' else getattr(e,'last_reason','interrupted')
            if e.delivery_state == 'sent' and result.get('web_followup_evidence'):
                with self.mutex:
                    for reply_event in reply_events:
                        reply_event.web_followup_evidence = result['web_followup_evidence']
            if sent_parts:
                self.behavior.sent(e.group, not e.direct)
                self.trace(e,'sent',message_id=last_mid,searched=searched,segments_total=len(parts),segments_sent=sent_parts)
                self.audit.write('sent', attempt=result['attempt'], local_meme=bool(e.local_sticker), receive_delay_ms=e.delay_ms, identity_check_ms=preflight_ms, qq_send_ms=send_ms, controller_to_ack_ms=(self.clock() - e.received) * 1000, qq_event_to_ack_ms=(self.clock() - e.at) * 1000, searched=searched, segments_total=len(parts), segments_sent=sent_parts)
        except SendUnknown:
            e.delivery_state='unknown'
            e.delivery_segments.append(dict(index=sent_parts,state='unknown'))
            reason = 'send_unknown' if sid is not None else 'onebot_preflight_failed'
            e.delivery_reason=reason
            self.store.trip(reason)
            self.trace(e,'send_failed',reason=reason)
            self.audit.write('failure', kind=reason)
        except SendFailed as exc:
            e.delivery_state='partial' if sent_parts else 'failed'
            e.delivery_segments.append(dict(index=sent_parts,state='failed'))
            # The gateway rejected before any physical handoff: not a sent
            # message and not an ambiguous one, so record a plain failure.
            if sid is not None:
                self.store.send_failed(sid)
            detail = ''
            cause = getattr(exc, '__cause__', None) or exc
            if cause and getattr(cause, 'args', None):
                detail = str(cause.args[0])[:120]
            e.delivery_reason='send_failed'
            self.trace(e,'send_failed',reason='send_failed',detail=detail)
            self.audit.write('failure', kind='send_failed', detail=detail)
        except Exception:
            e.delivery_state='unknown' if sid is not None else 'failed'
            e.delivery_segments.append(dict(index=sent_parts,state=e.delivery_state))
            reason = 'send_unknown' if sid is not None else 'onebot_preflight_failed'
            e.delivery_reason=reason
            self.store.trip(reason)
            self.trace(e,'send_failed',reason=reason)
            self.audit.write('failure', kind=reason)
        finally:
            if sent_parts:
                try:
                    self._heartflow().record_reply(
                        e, delivered_parts,
                        thought=str((result or {}).get('thought') or ''),
                        truncated=(sent_parts < len(parts)),
                        target_is_bot=self._event_is_bot(e),
                    )
                except Exception as exc:
                    self.audit.write('heartflow_record_reply_failed', exception_type=type(exc).__name__)
            if sent_parts and self.capabilities and callable(getattr(self.capabilities, 'record_reply', None)):
                try:
                    self.capabilities.record_reply(e, list(e.delivery_segments))
                except Exception as exc:
                    self.audit.write('reply_memory_failed', reason=type(exc).__name__)
            e.last_sent_mid = last_mid or ''
            if defer_driver_completion:
                self.sender._event_context.defer_driver_completion=False
                status='unknown' if getattr(e,'delivery_state','')=='unknown' else 'sent' if sent_parts else 'rejected'
                self.p203['owners'].complete_action(e.driver_action,dict(status=status,receipt={'message_id':last_mid or ''}))
        # Write only acknowledged parts, after the whole sending loop. Updating
        # our own episodes must not invalidate the in-flight memory snapshot.
        if self.capabilities:
            for mid,part in delivered_parts:
                try:
                    self.capabilities.collect(e, mid, part, origin=e.reply_origin)
                except (ValueError, OSError, sqlite3.Error):
                    self.trace(e, 'memory_collect_failed', reason='memory_unavailable_or_disabled')
        if self.clock() - self.last_prune > 3600:
            self.store.prune(self.clock())
            if self.closure:self.closure.prune()
            self.last_prune = self.clock()

    def worker(self):
        while not self.stopping.is_set():
            try:
                if self.runtime is not None and time.monotonic() - self.last_runtime_heartbeat >= 5:
                    self.runtime.maintain(self.runtime_conversations)
                    self.last_runtime_heartbeat = time.monotonic()
                self.schedule_quiet()
                if self.process_one():
                    continue
                with self.ready:
                    if self.stopping.is_set():
                        break
                    delay = min([max(0.01, due - self.clock()) for _, due in self.pending.values()] or [1.0])
                    self.ready.wait(min(delay, 1.0))
            except Exception as exc:
                frames = traceback.extract_tb(exc.__traceback__)
                location = f'{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}' if frames else ''
                self.store.trip('worker_internal_error')
                self.audit.write('failure', kind='worker_internal_error',
                                 exception_type=type(exc).__name__, location=location)
                with self.ready:
                    self.pending.clear()

    def hydrate_history(self, *, only_empty=True):
        """Restore up to CONTEXT_LIMIT recent messages per group from local history."""
        cap = getattr(self, 'capabilities', None)
        mem = getattr(cap, 'memory', None) if cap is not None else None
        ctrl_fn = getattr(mem, 'control', None) if mem is not None else None
        store = getattr(mem, 'store', None) if mem is not None else None
        if not callable(ctrl_fn) or store is None:
            return 0
        try:
            if not (ctrl_fn() or {}).get('enabled'):
                return 0
        except Exception as exc:
            self.audit.write('hydrate_history_control_failed', exception_type=type(exc).__name__)
            return 0
        bot_qq = str(self.c.get('bot_qq') or '')
        if not bot_qq:
            return 0
        now = self.clock()
        loaded = 0
        rows_by_group = {}
        try:
            with self.mutex:
                groups = list(self.history.keys())
            with store.connect() as db:
                for group in groups:
                    with self.mutex:
                        ring = self.history.get(group)
                        if ring is None or (only_empty and len(ring) > 0):
                            continue
                    prefix = (f"{bot_qq}:direct:{group.split(':', 1)[1]}"
                              if str(group).startswith('private:')
                              else f"{bot_qq}:group:{group}")
                    rows_by_group[group] = db.execute(
                        '''SELECT id, sender_id, sender, timestamp, content, source_id, reply_to
                           FROM messages
                           WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?)
                           ORDER BY timestamp DESC, id DESC LIMIT ?''',
                        (prefix, prefix + ':%', CONTEXT_LIMIT * 2),
                    ).fetchall()
        except Exception as exc:
            self.audit.write('hydrate_history_load_failed', exception_type=type(exc).__name__)
            return 0
        for group, rows in rows_by_group.items():
            events, seen_mids = [], set()
            for r in rows:
                content = str(r['content'] or '').strip()
                if not content or fp.COMMAND_CHATTER.search(content):
                    continue
                mid = str(r['source_id'] or f"hist:{r['id']}")
                if mid in seen_mids:
                    continue
                seen_mids.add(mid)
                ts = float(r['timestamp'] or 0) / 1000.0
                if ts <= 0 or ts > now + 60 or (now - ts) > 7 * 86400:
                    continue
                reply_ids = ()
                rt_raw = r['reply_to']
                if isinstance(rt_raw, str) and rt_raw.strip().startswith('{'):
                    try:
                        rt = json.loads(rt_raw)
                        if isinstance(rt, dict) and rt.get('source_id'):
                            reply_ids = (str(rt['source_id']),)
                    except ValueError:
                        pass
                ev = Event(group, str(r['sender_id'] or ''), mid, content, ts, ts,
                           False, False, 0.0, reply_ids=reply_ids)
                ev.nickname = str(r['sender'] or ev.user)
                events.append(ev)
                if len(events) >= CONTEXT_LIMIT:
                    break
            if not events:
                continue
            with self.mutex:
                ring = self.history.get(group)
                if ring is None or (only_empty and len(ring) > 0):
                    continue
                existing = {x.mid for x in ring}
                for ev in reversed(events):
                    if ev.mid not in existing:
                        ring.append(ev)
                        existing.add(ev.mid)
                        loaded += 1
        return loaded

    def start(self):
        self.hydrate_history()
        if self.tasks:
            self.tasks.start()
        self.thread = threading.Thread(target=self.worker, name='model-worker', daemon=True)
        self.thread.start()

    def set_paused(self, paused, notify=True):
        resume_revision=None
        if self.runtime is not None and not paused:
            resumed=self.runtime.assert_resume_allowed()
            resume_revision=resumed.get('runtime_revision') if isinstance(resumed,dict) else None
        # Persist first, then drop queued work under the ingress lock so a pause cannot race
        # a dispatch; an in-flight generation is suppressed by the blocked() rechecks.
        with self.ready:
            if not paused and self.store.get('paused','0') != '1' and getattr(self,'resume_revision',None)==resume_revision:
                return  # Repeated explicit start is not a new generation or a cancellation.
            if not paused:self.resume_revision=resume_revision
            with self.store.lock:
                self.store.db.execute("INSERT INTO meta VALUES ('notification_epoch','1') "
                    "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
            self.store.set('paused', '1' if paused else '0')
            if self.store.get('accept_after'):
                self.store.set('accept_after', math.floor(self.clock()))
            self.generation_epoch += 1
            self.behavior.clear()
            discarded=list(self.pending.values())
            self.pending.clear()
            for history in self.history.values():
                history.clear()
            self.ready.notify_all()
        if not paused:
            self.hydrate_history()
        if self.closure:
            for candidate,_ in discarded:
                try:self.closure.settle(candidate.record_id,'cancelled',reason='manual_pause')
                except RuntimeError as exc:
                    self.audit.write('closure_settle_failed',record_id=str(getattr(candidate,'record_id','') or ''),reason='manual_pause',exception_type=type(exc).__name__)
        if self.runtime is not None and paused and notify:
            # Local suppression is durable before attempting the central write.
            self.runtime.pause_global()

    def control(self, action):
        # Does not hold the dispatch lock: stop/pause immediately signals model result suppression.
        if action == 'diagnostics':
            return self.traces.snapshot()
        if action == 'pause':
            self.set_paused(True)
        elif action == 'resume':
            self.set_paused(False)
        elif action == 'reset-circuit':
            self.store.set('circuit', '')
            self.store.set('consecutive_errors', 0)
            self.store.set('paused', 1)  # Manual resume separately; never sends cached triggers.
        elif action == 'stop':
            self.set_paused(True, notify=False)
            self.store.set('emergency_stop', 1)
            if self.tasks:
                self.tasks._cancel_current()
                with self.store.lock:
                    self.store.db.execute("UPDATE tasks SET status='cancelled',ended=?,error='emergency_stop' WHERE status='queued'", (self.clock(),))
            if self.runtime is not None:
                self.runtime.engage_stop()
        elif action == 'reset-stop':
            if self.runtime is not None:
                self.runtime.assert_resume_allowed()
            self.store.set('emergency_stop', 0)
            self.set_paused(True)
        elif action == 'shutdown':
            self.stopping.set()
            self.set_paused(True, notify=False)
            if self.tasks:
                self.tasks.stop()
        elif action != 'status':
            raise ValueError('Unknown control action')
        if action != 'status':
            with self.ready:
                self.pending.clear()
                self.ready.notify_all()
        with self.mutex:
            snapshot = {'revision': 'fish-local-2026-10-20', 'pid':os.getpid(), 'source_sha256': self.source_sha256, 'module_sha256':self.module_sha256, 'persona_sha256': digest(self.persona),
                        'chat_output_limits': {'normal_body_codepoints':self.c['behavior']['reply_chars'],
                                               'serious_body_codepoints':self.c['behavior']['serious_reply_chars'],
                                               'source_area_codepoints':self.c['behavior']['source_links_chars'],
                                               'max_source_links':2,'model_max_output_tokens':self.c['model']['max_output_tokens'],
                                               'output_tokens_by_kind':dict(self.c['model']['output_tokens_by_kind'])},
                        'emergency_stop': self.store.get('emergency_stop') == '1', 'mode': self.c['mode'], 'queued_groups': len(self.pending), 'counters': dict(self.counts), 'last_reason': getattr(self, 'last_reason', '')}
        if self.runtime is not None:
            snapshot['unified_runtime'] = self.runtime.status()
        return {**self.store.stats(self.clock()), **snapshot, 'limits': self.store.remaining(self.c, self.clock())}


class LimitedServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = os.name != 'nt'
    request_queue_size = 8
    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(*args)

    def server_bind(self):
        if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(3)
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # No raw request or exception output.


def handler_for(controller, event_token, admin_token):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, value):
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                limit = controller.c['listener']['max_body_bytes']
                n = int(self.headers.get('Content-Length', '-1'))
                if n < 0 or n > limit or self.headers.get('Transfer-Encoding'):
                    return self.reply(413, {})
                body = self.rfile.read(n)
                if len(body) != n:
                    return self.reply(400, {})
                if self.path == '/events':
                    auth = self.headers.get('Authorization', '')
                    sig = self.headers.get('X-Signature', '')
                    expected = 'sha1=' + hmac.new(event_token.encode(), body, hashlib.sha1).hexdigest()
                    if not event_token or not (hmac.compare_digest(auth, 'Bearer ' + event_token) or hmac.compare_digest(sig, expected)):
                        return self.reply(401, {})
                    value = json.loads(body)
                    if not isinstance(value, dict):
                        return self.reply(400, {})
                    # No OneBot quick-operation response: sending happens only through bounded worker.
                    controller.ingest(value)
                    return self.reply(200, {})
                if self.path.startswith('/control/'):
                    if not admin_token or not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + admin_token):
                        return self.reply(401, {})
                    action = self.path.removeprefix('/control/')
                    value = controller.control(action)
                    self.reply(200, value)
                    if action == 'shutdown':
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                return self.reply(404, {})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return
            except (ValueError, TypeError, KeyError):
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    return self.reply(400, {})
            except Exception:
                controller.store.trip('ingress_internal_error')
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    return self.reply(500, {})
    return Handler


def run(c, confirmed_groups):
    # Never let the executable entrypoint silently run outside unified control.
    cfg = c.get('unified_runtime', {})
    if not cfg.get('enabled'):
        raise RuntimeBlocked('unified_runtime_required')
    runtime = UnifiedRuntime(LoopbackAPI(cfg['base_url']), name=cfg['name'],
                             instance=cfg['instance'], account=c['bot_qq'],
                             allow_real_transport=bool(cfg.get('real_transport')))
    if not c['authorized_groups'] or not c['bot_qq'].isdigit():
        raise ValueError('Set bot_qq and explicitly authorized test groups first')
    if c['mode'] == 'live':
        if set(confirmed_groups) != set(c['authorized_groups']) or not c['cloud_processing_approved']:
            raise ValueError('Live requires --confirm-live for every authorized test group AND cloud_processing_approved=true')
        if not os.environ.get(c['model']['key_env']) or not os.environ.get(c['onebot']['token_env']):
            raise ValueError('Missing model key or OneBot HTTP token environment variable')
    event_token = os.environ.get(c['listener']['event_token_env'], '')
    if len(event_token) < 16:
        raise ValueError('Set QQ_EVENT_TOKEN to a fresh random secret of at least 16 characters')
    directory = pathlib.Path(c['state_directory'])
    directory.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        stack.enter_context(InstanceLock(directory / 'instance.lock'))
        for group in sorted(c['authorized_groups']):
            stack.enter_context(InstanceLock(group_lock_path(c['bot_qq'], group)))
        # A missing DB in a previously initialized directory is not treated as a fresh budget.
        db_path, marker = directory / 'state.sqlite3', directory / 'initialized.json'
        if marker.exists() and not db_path.exists():
            raise RuntimeError('Budget database missing; restore original runtime directory, do not reset quotas')
        store = Store(db_path)
        store.set('accept_after', math.floor(time.time()))
        stack.callback(store.close)
        write_private(marker, {'version': 1})
        audit = Audit(directory)
        stack.callback(audit.close)
        runtime.register()
        stack.callback(runtime.retire)
        # Managed live mode uses the real model behind the unified budget ledger;
        # every send still belongs to the gateway. Observe mode keeps it disabled.
        model = DeepSeek(c, budget=runtime, audit=audit) if c['mode'] == 'live' else None
        controller = Controller(c, store, audit, model, None, runtime=runtime)
        import secrets
        admin = secrets.token_urlsafe(32)
        srv = LimitedServer((c['listener']['host'], c['listener']['port']), handler_for(controller, event_token, admin))
        stack.callback(srv.server_close)
        write_private(directory / 'control.json', {'port': srv.server_port, 'token': admin})
        controller.start()
        def halt(*_):
            controller.control('shutdown')
            threading.Thread(target=srv.shutdown, daemon=True).start()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, halt)
        print('Controller started: ' + c['mode'] + '. No model calls occur while idle. Ctrl+C to stop.')
        audit.write('started', mode=c['mode'], groups=len(c['authorized_groups']))
        try:
            srv.serve_forever(poll_interval=0.2)
        finally:
            controller.control('shutdown')
            if controller.thread:
                controller.thread.join(timeout=c['model']['timeout_seconds'] + c['onebot']['timeout_seconds'] * 3 + 5)
            audit.write('stopped')
            audit.close()
            (directory / 'control.json').unlink(missing_ok=True)


def remote_control(c, action):
    meta = read_json(pathlib.Path(c['state_directory']) / 'control.json')
    req = urllib.request.Request(f"http://127.0.0.1:{meta['port']}/control/{action}", data=b'{}', headers={'Authorization': 'Bearer ' + meta['token'], 'Content-Type': 'application/json'}, method='POST')
    with opener().open(req, timeout=5) as r:
        print(json.dumps(json.load(r), ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--config', default=str(ROOT / 'config.json'))
    sub = p.add_subparsers(dest='command', required=True)
    r = sub.add_parser('run')
    r.add_argument('--confirm-live', action='append', default=[])
    sub.add_parser('check')
    for action in ('status', 'pause', 'resume', 'stop', 'shutdown', 'reset-stop'):
        sub.add_parser(action)
    r = sub.add_parser('reset-circuit')
    r.add_argument('--ack', required=True, choices=['I_HAVE_REVIEWED_THE_CAUSE'])
    sub.add_parser('stats-offline')
    sub.add_parser('search-diagnostics')
    args = p.parse_args()
    try:
        c = load_config(args.config)
        if args.command == 'run':
            run(c, args.confirm_live)
        elif args.command == 'check':
            persona = load_persona(c)
            print(json.dumps({'valid': True, 'mode': c['mode'], 'persona_utf8_bytes': len(persona.encode()), 'groups': len(c['authorized_groups']), 'no_network_requests': True}))
        elif args.command == 'stats-offline':
            path = pathlib.Path(c['state_directory']) / 'state.sqlite3'
            # Read-only stats: do not create DB or resolve uncertain reservations offline.
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
            rows = db.execute('SELECT status,COUNT(*),SUM(tokens),SUM(cost_micro) FROM attempts GROUP BY status').fetchall()
            print(json.dumps({'attempts_by_status': rows, 'cost_unit': 'micro_USD_conservative'}, indent=2))
            db.close()
        elif args.command == 'search-diagnostics':
            path = pathlib.Path(c['state_directory']) / 'state.sqlite3'
            if not path.exists():
                print(json.dumps({'search_enabled': bool(c['search']['enabled']), 'state_db': 'missing'}, indent=2))
                return 0
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
            meta = dict(db.execute("SELECT key,value FROM meta WHERE key LIKE 'search_%' OR key LIKE 'throttle_%'").fetchall())
            rows = db.execute("SELECT kind,status,COUNT(*),COALESCE(SUM(cost_micro),0) FROM tool_attempts GROUP BY kind,status").fetchall()
            db.close()
            print(json.dumps({
                'search_enabled': bool(c['search']['enabled']),
                'last_at': float(meta.get('search_last_at', 0) or 0),
                'last_at_local': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(float(meta.get('search_last_at', 0) or 0))) if float(meta.get('search_last_at', 0) or 0) > 0 else '',
                'last_ok': meta.get('search_last_ok', ''),
                'last_error': meta.get('search_last_error', ''),
                'last_result_count': meta.get('search_last_count', ''),
                'throttle_reason': meta.get('throttle_reason', ''),
                'throttle_until': float(meta.get('throttle_until', 0) or 0),
                'tool_attempts': rows,
                'hour_limit': c['search']['per_hour'],
                'day_limit': c['search']['per_day'],
            }, ensure_ascii=False, indent=2))
        else:
            remote_control(c, args.command)
    except Exception as e:
        # Do not print exception strings from external libs; local validation is intentionally generic here.
        print('Operation failed (' + type(e).__name__ + '). Check README and local config; secrets were not logged.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
