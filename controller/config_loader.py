"""Configuration loading, URL validation, time/digest helpers, and OS instance lock."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import re
import urllib.parse

import fish_policy as fp
import local_trace
import provider_profiles
import research

CONTEXT_LIMIT = 30
# Tolerate modest local-vs-QQ clock drift (e.g. unsynced Windows clock) without
# accepting far-future timestamps.
MAX_FUTURE_EVENT_SKEW_SECONDS = 30

ROOT = pathlib.Path(__file__).resolve().parent
CST = dt.datetime.now().astimezone().tzinfo

# A local gate, cooldown or budget block is not a reply. These reasons must
# stay silent instead of turning into the "我在..." fallback message.
SILENT_REASONS = frozenset({
    'blocked', 'paused', 'stopped', 'stopping', 'emergency_stop',
    'request_gap', 'model_call_limit', 'input_limit', 'tool_limit', 'search_quota',
    'stale_candidate', 'stale_retry', 'stale_queue', 'cooldown_wait',
    'send_cooldown', 'user_cooldown', 'proactive_quota', 'queue_full', 'busy_drop',
    'probability_skip', 'duplicate', 'stale_event', 'admin_command_ignored',
    'attention_ignore', 'attention_observe',
    'read_only_group', 'observe_no_model', 'private_or_other_dialogue',
    'two_person_dialogue', 'conversation_moved_on', 'memory_changed', 'social_execution_revoked',
    'master_left_group', 'object_disabled', 'object_cooldown', 'object_reply_limit',
    'budget_requests_or_tokens', 'budget_cost', 'budget_exceeded', 'budget_unavailable',
    'local_hour_request_safety_limit', 'local_day_request_safety_limit',
    'local_hour_token_safety_limit', 'local_cost_safety_limit',
    'consecutive_errors', 'model_authentication_failed',
    'send_unknown', 'send_failed', 'onebot_preflight_failed', 'group_read_only',
    'worker_internal_error', 'reply_body_limit', 'reply_source_limit',
    'reply_sources_invalid', 'model_silent',
})


def silent_reason(result, last_reason=''):
    """Return the reason a model result must stay silent, or '' for fallback."""
    if result is not None and result.get('kind')=='silent':
        return 'model_silent'
    if last_reason in SILENT_REASONS:
        return last_reason
    return ''


def day_start(now):
    d = dt.datetime.fromtimestamp(now, CST).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


def digest(value):
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()


def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding='utf-8-sig'))


def local_url(value, https_only=False):
    """OneBot must stay loopback HTTP. Model endpoints use ``model_url``."""
    u = urllib.parse.urlparse(value)
    if u.username or u.password or u.query or u.fragment:
        raise ValueError('URL must not contain credentials, query or fragment')
    if https_only:
        # Legacy callers that still ask for the model branch get the generic
        # provider validation instead of the old DeepSeek-only allowlist.
        return model_url(value)
    if u.scheme != 'http' or u.hostname not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('OneBot endpoint must be loopback HTTP')
    return value.rstrip('/')


def model_url(value):
    """Any HTTPS model root, or loopback HTTP. No vendor is hard-coded."""
    return provider_profiles.normalize_base(value)


def load_config(path):
    path = pathlib.Path(path).resolve()
    c = read_json(path)
    if c['mode'] not in ('observe', 'live'):
        raise ValueError('mode must be observe or live')
    if c['listener']['host'] != '127.0.0.1':
        raise ValueError('Listener must bind 127.0.0.1')
    c['authorized_groups'] = [str(x) for x in c['authorized_groups']]
    if len(set(c['authorized_groups'])) != len(c['authorized_groups']) or len(c['authorized_groups']) > 8:
        raise ValueError('Use at most eight distinct explicitly authorized groups')
    if any(not x.isdigit() for x in c['authorized_groups']):
        raise ValueError('Group IDs must contain digits only')
    c['reply_groups'] = [str(x) for x in c.get('reply_groups', c['authorized_groups'])]
    if (len(set(c['reply_groups'])) != len(c['reply_groups'])
            or any(x not in c['authorized_groups'] for x in c['reply_groups'])):
        raise ValueError('reply_groups must be a distinct subset of authorized_groups')
    c['bot_qq'] = str(c['bot_qq'])
    c['known_bot_ids'] = [str(x) for x in c['known_bot_ids']]
    a = c.get('admin') or {}
    if not isinstance(a, dict):
        raise ValueError('admin must be an object')
    admin_qq = str(a.get('admin_qq', '')).strip()
    pause_text = str(a.get('pause_text', '')).strip()
    resume_text = str(a.get('resume_text', '')).strip()
    if not admin_qq.isdigit() or not pause_text or not resume_text or pause_text == resume_text:
        raise ValueError('Set admin_qq plus two distinct pause/resume command texts')
    if len(pause_text) > 100 or len(resume_text) > 100:
        raise ValueError('Admin command text too long')
    if admin_qq == c['bot_qq']:
        raise ValueError('admin_qq must differ from bot_qq')
    control_qqs = a.get('control_qqs', [])
    if not isinstance(control_qqs, list) or len(control_qqs) > 2:
        raise ValueError('admin.control_qqs must list at most two control QQ numbers')
    normalized_control = []
    for qq in control_qqs:
        qq = str(qq).strip()
        if not re.fullmatch(r'[1-9][0-9]{4,11}', qq):
            raise ValueError('Each admin.control_qqs entry must be a 5-12 digit QQ number')
        if qq in (admin_qq, c['bot_qq']):
            raise ValueError('admin.control_qqs must differ from admin_qq and bot_qq')
        if qq not in normalized_control:
            normalized_control.append(qq)
    projects = a.get('projects') or {}
    if not isinstance(projects, dict) or len(projects) > 20:
        raise ValueError('admin.projects must be an object of at most 20 aliases')
    normalized_projects = {}
    for alias, project_path in projects.items():
        alias = str(alias).strip()
        if not alias or len(alias) > 32 or not pathlib.Path(str(project_path)).is_absolute():
            raise ValueError('Each project alias needs an absolute local path')
        normalized_projects[alias] = str(pathlib.Path(str(project_path)))
    tasks = a.get('tasks') or {}
    if not isinstance(tasks, dict):
        raise ValueError('admin.tasks must be an object')
    tasks.setdefault('enabled', True)
    tasks.setdefault('queue_limit', 3)
    tasks.setdefault('max_output_bytes', 65536)
    for key in ('timeout_seconds', 'max_requests', 'max_tokens', 'max_usd_per_task', 'queue_limit', 'max_output_bytes'):
        value = tasks.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'admin.tasks.{key} must be positive')
    if not isinstance(tasks['enabled'], bool):
        raise ValueError('admin.tasks.enabled must be boolean')
    c['admin'] = {'admin_qq': admin_qq, 'control_qqs': normalized_control,
                  'pause_text': pause_text, 'resume_text': resume_text,
                  'projects': normalized_projects, 'tasks': tasks}
    st = c.get('stickers') or {}
    if not isinstance(st, dict):
        raise ValueError('stickers must be an object')
    st.setdefault('enabled', True)
    st.setdefault('index_path', 'runtime/stickers.json')
    st.setdefault('max_candidates', 20)
    st.setdefault('refresh_limit', 48)
    st.setdefault('probability', 0.0)
    if not isinstance(st['enabled'], bool) or not 0 <= float(st['probability']) <= 1:
        raise ValueError('Invalid stickers flags')
    if not isinstance(st['max_candidates'], int) or not isinstance(st['refresh_limit'], int) or st['refresh_limit'] > 200:
        raise ValueError('Invalid sticker limits')
    c['stickers'] = st
    b = c['behavior']
    b.setdefault('serious_reply_chars', 1000)
    b.setdefault('source_links_chars', 1000)
    b.setdefault('current_message_chars', 2000)
    b.setdefault('segment_chat_replies', False)
    b.setdefault('segment_chars', 300)
    b.setdefault('segment_delay_seconds', 1.5)
    b.setdefault('segment_max_parts', 3)
    b.setdefault('auto_mention', True)
    if not isinstance(b['auto_mention'], bool):
        raise ValueError('behavior.auto_mention must be boolean')
    if not 0 <= b['proactive_probability'] <= 1 or not 1 <= b['context_messages'] <= CONTEXT_LIMIT:
        raise ValueError('Invalid probability/context limit')
    for section, keys in {
        'budget': ['requests_per_hour', 'requests_per_day', 'tokens_per_hour', 'tokens_per_day', 'daily_usd', 'input_usd_per_million_ceiling', 'output_usd_per_million_ceiling', 'price_safety_factor'],
        'model': ['timeout_seconds', 'max_input_tokens', 'max_output_tokens'],
        'behavior': ['proactive_cooldown_seconds', 'proactive_per_minute', 'proactive_per_day', 'continuation_seconds', 'max_wait_seconds', 'content_dedup_seconds', 'send_cooldown_seconds', 'user_cooldown_seconds', 'request_gap_seconds', 'max_event_age_seconds', 'context_age_seconds', 'message_chars', 'reply_chars', 'queue_groups'],
        'errors': ['backoff_base_seconds', 'backoff_cap_seconds', 'consecutive_threshold'],
    }.items():
        for key in keys:
            value = c[section][key]
            if not isinstance(value, (float, int)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{section}.{key} must be finite and positive')
    if not 0 <= c['errors']['max_429_retries'] <= 2:
        raise ValueError('max_429_retries must be 0..2')
    if not 0 <= b['batch_seconds'] <= 2 or b['queue_groups'] > 8:
        raise ValueError('Invalid batching/queue bounds')
    for k in ['proactive_per_minute', 'proactive_per_day', 'context_messages', 'reply_chars', 'message_chars', 'queue_groups', 'continuation_seconds', 'max_wait_seconds', 'current_message_chars']:
        if not isinstance(b[k], int):
            raise ValueError(f'{k} must be integer')
    if not b['message_chars'] <= b['current_message_chars'] <= 4000:
        raise ValueError('current_message_chars must cover message_chars and stay bounded')
    for k in ['max_input_tokens', 'max_output_tokens']:
        if not isinstance(c['model'][k], int):
            raise ValueError(f'{k} must be integer')
    # The legacy field counts serialized UTF-8 bytes, not provider tokens. Keep
    # reading it for old configs but expose the real meanings separately.
    c['model'].setdefault('max_payload_bytes', c['model']['max_input_tokens'])
    c['model'].setdefault('max_context_tokens', 64000)
    if (not isinstance(c['model']['max_payload_bytes'], int)
            or isinstance(c['model']['max_payload_bytes'], bool)
            or c['model']['max_payload_bytes'] <= 0):
        raise ValueError('model.max_payload_bytes must be a positive integer')
    if (not isinstance(c['model']['max_context_tokens'], int)
            or isinstance(c['model']['max_context_tokens'], bool)
            or not 8192 <= c['model']['max_context_tokens'] <= 2000000):
        raise ValueError('model.max_context_tokens must be 8192..2000000')
    b.setdefault('context_extended_messages', max(8, int(b['context_messages'])))
    if (not isinstance(b['context_extended_messages'], int)
            or not 1 <= b['context_extended_messages'] <= CONTEXT_LIMIT):
        raise ValueError('behavior.context_extended_messages must be 1..30')
    b.setdefault('persona_core_mode', 'full')
    if b['persona_core_mode'] not in ('full', 'core'):
        raise ValueError('behavior.persona_core_mode must be full or core')
    if c['model']['max_output_tokens'] > 4096 or b['reply_chars'] > 500:
        raise ValueError('Chat output bounds too large')
    for key in ('serious_reply_chars', 'source_links_chars'):
        value = b[key]
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 1000:
            raise ValueError('Invalid behavior.' + key)
    if b['reply_chars'] > b['serious_reply_chars']:
        raise ValueError('Serious reply limit must cover ordinary replies')
    if not isinstance(b['segment_chat_replies'], bool):
        raise ValueError('Invalid behavior.segment_chat_replies')
    if not isinstance(b['segment_chars'], int) or isinstance(b['segment_chars'], bool) or not 1 <= b['segment_chars'] <= b['reply_chars']:
        raise ValueError('Invalid behavior.segment_chars')
    if not isinstance(b['segment_max_parts'], int) or isinstance(b['segment_max_parts'], bool) or not 1 <= b['segment_max_parts'] <= 5:
        raise ValueError('Invalid behavior.segment_max_parts')
    segment_delay = b['segment_delay_seconds']
    if not isinstance(segment_delay, (int, float)) or isinstance(segment_delay, bool) or not math.isfinite(segment_delay) or not 0 <= segment_delay <= 10:
        raise ValueError('Invalid behavior.segment_delay_seconds')
    if not 1 <= int(c['listener']['port']) <= 65535 or not 1024 <= c['listener']['max_body_bytes'] <= 262144:
        raise ValueError('Invalid listener limits')
    if not 1 <= c['errors']['consecutive_threshold'] <= 10:
        raise ValueError('Invalid circuit threshold')
    local_url(c['onebot']['base_url'])
    local_url(c['model']['base_url'], True)
    if c['budget']['price_safety_factor'] < 1:
        raise ValueError('price_safety_factor must be >= 1')
    s = c.get('search') or {}
    if not isinstance(s, dict):
        raise ValueError('search must be an object')
    s.setdefault('enabled', True)
    for key in ('per_hour', 'per_day', 'count', 'timeout_seconds', 'max_response_bytes', 'max_summary_chars', 'max_content_chars', 'max_query_chars', 'price_usd_per_request'):
        value = s.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'search.{key} must be finite and positive')
    for key in ('per_hour', 'per_day', 'count', 'timeout_seconds', 'max_response_bytes', 'max_summary_chars', 'max_content_chars', 'max_query_chars'):
        if not isinstance(s[key], int):
            raise ValueError(f'search.{key} must be integer')
    if not 1 <= s['count'] <= 5 or s['per_day'] < s['per_hour']:
        raise ValueError('Invalid search count/quota')
    s.setdefault('base_url', c['model']['base_url'])
    s.setdefault('tools_path', '/v1/tools/search')
    s.setdefault('fetch_path', '/v1/tools/fetch')
    s.setdefault('need_content', False)
    if not isinstance(s['enabled'], bool) or not isinstance(s['need_content'], bool):
        raise ValueError('search flags must be boolean')
    if not s['tools_path'].startswith('/v1/tools/') or not s['fetch_path'].startswith('/v1/tools/'):
        raise ValueError('Invalid search paths')
    local_url(s['base_url'], True)
    c['search'] = s
    for k in ('persona_path', 'memory_path', 'state_directory'):
        if c[k]:
            p = pathlib.Path(c[k])
            c[k] = str(p if p.is_absolute() else path.parent / p)
    research.configure(c)
    local_trace.configure(c)
    return fp.configure(c)


class InstanceLock:
    """OS lock released on crash; unlike PID files, no stale lock removal needed."""
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        if self.file.seek(0, os.SEEK_END) == 0:
            self.file.write(b'0')
        self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise RuntimeError('Another controller owns this lock') from None
        return self

    def __exit__(self, *_):
        if self.file:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()


def group_lock_path(bot, group):
    # Machine/user-wide across installations and config paths; bot/group privacy hashed.
    import tempfile
    return pathlib.Path(tempfile.gettempdir()) / 'qq-controller-locks' / (digest(f'{bot}:{group}') + '.lock')
