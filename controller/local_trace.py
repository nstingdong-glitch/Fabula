"""Ephemeral, bounded local diagnostics. Never records reasoning or environment."""
import collections
import json
import os
import re
import threading


def configure(c):
    d=c.setdefault('diagnostics',{})
    for key,default,maximum in [('max_turns',20,50),('ttl_seconds',7200,86400),('max_bytes',2097152,2097152),('max_turn_bytes',65536,65536)]:
        v=d.setdefault(key,default)
        if not isinstance(v,int) or isinstance(v,bool) or not 1<=v<=maximum: raise ValueError('Invalid diagnostics.'+key)
    return d


_SENSITIVE_KEY_RE = re.compile(
    r'reasoning|thought|authorization|x-goog-api-key|api.?key|access.?token|secret',
    re.I,
)
_SECRET_TOKEN_RE = re.compile(
    r'(?:(?i:sk-[A-Za-z0-9_-]+|Bearer\s+\S+)'
    r'|AIza[0-9A-Za-z_-]{30,}'
    r'|ya29\.[0-9A-Za-z._-]{20,}'
    r'|AQ\.[0-9A-Za-z._-]{20,}'
    r'|gh[pousr]_[A-Za-z0-9_]{20,})'
)
_KV_SECRET_RE = re.compile(
    r'(?i)((?:x-goog-api-key|api[_-]?key|access[_-]?token|password|密码|密钥)\s*[=:：]\s*)[^\s,;，；"}]+'
)
_QUERY_SECRET_RE = re.compile(
    r'(?i)([?&](?:token|key|api_key|auth|signature)=)[^&\s]+'
)
_DATA_IMAGE_RE = re.compile(r'data:image/[^\s]+')
_REASONING_TAG_RE = re.compile(
    r'(?is)<(?:think|thinking|reasoning)>.*?(?:</(?:think|thinking|reasoning)>|$)'
)


def _encoded_len(obj):
    return len(json.dumps(obj, ensure_ascii=False).encode('utf-8'))


class Traces:
    def __init__(self, c, clock):
        self.c, self.clock = c, clock
        self.settings = configure(c)
        self.items = collections.OrderedDict()
        self._item_bytes = {}
        self._total_bytes = 0
        self._extra_secrets = []
        self.lock = threading.RLock()

    @property
    def secrets(self):
        env_names = []
        for section, field in (
            ('model', 'key_env'),
            ('onebot', 'token_env'),
            ('listener', 'event_token_env'),
        ):
            name = (self.c.get(section) or {}).get(field)
            if isinstance(name, str) and name and name not in env_names:
                env_names.append(name)
        for fallback in ('API_KEY', 'LEARNING_API_KEY', 'VISION_API_KEY'):
            if fallback not in env_names:
                env_names.append(fallback)
        values = [os.environ.get(name, '') for name in env_names]
        if self._extra_secrets:
            values.extend(self._extra_secrets)
        seen, result = set(), []
        for secret in values:
            if isinstance(secret, str) and secret and secret not in seen:
                seen.add(secret)
                result.append(secret)
        return result

    @secrets.setter
    def secrets(self, value):
        self._extra_secrets = [s for s in (value or ()) if isinstance(s, str) and s]

    def clean(self, value):
        if isinstance(value, dict):
            return {k: self.clean(v) for k, v in value.items() if not _SENSITIVE_KEY_RE.search(str(k))}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if not isinstance(value, str):
            return value
        for secret in self.secrets:
            value = value.replace(secret, '[REDACTED]')
        value = _SECRET_TOKEN_RE.sub('[REDACTED]', value)
        value = _KV_SECRET_RE.sub(r'\1[REDACTED]', value)
        value = _QUERY_SECRET_RE.sub(r'\1[REDACTED]', value)
        value = _DATA_IMAGE_RE.sub('[IMAGE OMITTED]', value)
        value = _REASONING_TAG_RE.sub('[REASONING OMITTED]', value)
        return value

    def _drop_key(self, key):
        self.items.pop(key, None)
        self._total_bytes = max(0, self._total_bytes - self._item_bytes.pop(key, 0))

    def prune(self):
        now = self.clock()
        d = self.settings
        for key in list(self.items):
            if now - self.items[key]['at'] > d['ttl_seconds']:
                self._drop_key(key)
        while self.items and (len(self.items) > d['max_turns'] or self._total_bytes > d['max_bytes']):
            oldest_key, _ = self.items.popitem(last=False)
            self._total_bytes = max(0, self._total_bytes - self._item_bytes.pop(oldest_key, 0))

    def add(self, key, scope, event, **fields):
        if scope not in self.c['authorized_groups'] and scope != 'private:' + self.c['admin']['admin_qq']:
            return
        with self.lock:
            self.prune()
            row = self.items.get(key)
            if row is None:
                row = {'id': key, 'scope': scope, 'at': self.clock(), 'events': []}
                row_size = _encoded_len(row)
                self.items[key] = row
                self._item_bytes[key] = row_size
                self._total_bytes += row_size
            else:
                row_size = self._item_bytes.get(key)
                if row_size is None:
                    row_size = _encoded_len(row)
                    self._item_bytes[key] = row_size
            item = self.clean({'event': event, **fields})
            item_size = _encoded_len(item)
            delta = item_size + (2 if row['events'] else 0)
            if row_size + delta <= self.settings['max_turn_bytes']:
                row['events'].append(item)
                new_size = row_size + delta
            elif 'detail_omitted' not in row:
                row['detail_omitted'] = 'turn_byte_limit'
                new_size = _encoded_len(row)
            else:
                new_size = row_size
            self._item_bytes[key] = new_size
            self._total_bytes = max(0, self._total_bytes + (new_size - row_size))
            self.prune()

    def snapshot(self):
        with self.lock:
            self.prune()
            return {'retention': dict(self.settings), 'storage': 'process_memory_only', 'turns': list(self.items.values())}
