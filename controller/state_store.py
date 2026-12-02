"""Audit JSONL logger and SQLite state/budget/circuit-breaker store."""
from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import math
import pathlib
import re
import sqlite3
import threading
import time

import fish_policy as fp
import model_client
import provider_profiles
from config_loader import day_start, digest


class Audit:
    MODEL_NUMBERS = (
        'attempt', 'input_tokens', 'output_tokens', 'cached_tokens', 'cache_miss_tokens',
        'reasoning_tokens', 'model_ttft_ms', 'model_total_ms', 'http_status',
        'content_chars', 'visible_chars', 'hidden_chars', 'reasoning_chars', 'sse_deltas',
    )
    MODEL_ENUMS = {
        'stage': ('chat', 'search_answer', 'chat_style', 'task_ack'),
        'finish_reason': ('stop', 'tool_calls', 'function_call', 'length', 'content_filter'),
        'stream': ('sse', 'json'),
        'usage_state': ('known', 'unknown'),
        'tool_choice_mode': ('auto', 'none', 'required', 'named'),
        'reasoning_effort': ('minimal', 'low', 'medium', 'high', 'max'),
        'response_format': ('off', 'json_object', 'json_schema', 'text'),
    }

    @classmethod
    def model_fields(cls, fields):
        row = {}
        for key in cls.MODEL_NUMBERS:
            value = fields.get(key)
            if type(value) in (int, float) and 0 <= value < 10**16:
                row[key] = value
        for key, options in cls.MODEL_ENUMS.items():
            value = fields.get(key)
            if key == 'tool_choice_mode' and isinstance(value, dict) and value.get('type') == 'function':
                value = 'named'
            if isinstance(value, str) and value in options:
                row[key] = value
        for key in ('sse_done', 'streaming', 'blank_repair'):
            if type(fields.get(key)) is bool:
                row[key] = fields[key]
        coverage = fields.get('usage_coverage')
        if isinstance(coverage, dict):
            row['usage_coverage'] = {
                key: coverage[key] for key in (*model_client.TOKEN_FIELDS, 'reasoning_tokens')
                if type(coverage.get(key)) is bool
            }
        request = fields.get('request_meta')
        if isinstance(request, dict):
            for key in ('request_id', 'turn_id'):
                value = request.get(key)
                if isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}(?::[0-9]{1,6})?', value):
                    row[key] = value
            for key in ('tool_schema_bytes', 'image_bytes'):
                value = request.get(key)
                if type(value) is int and 0 <= value < 10**16:
                    row[key] = value
        return row

    def __init__(self, directory):
        directory = pathlib.Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.log = logging.getLogger('qq-controller.' + digest(directory))
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        if not self.log.handlers:
            handler = logging.handlers.RotatingFileHandler(directory / 'audit.jsonl', maxBytes=2_000_000, backupCount=5, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(message)s'))
            self.log.addHandler(handler)

    def write(self, event, **fields):
        if event == 'model_complete':
            # Tool transactions keep the full assistant message in memory.
            fields = self.model_fields(fields)
        self.log.info(json.dumps({'time': time.time(), 'event': event, **fields}, ensure_ascii=True))

    def close(self):
        # Windows keeps an open audit.jsonl locked; release handlers before cleanup/shutdown.
        for handler in list(self.log.handlers):
            handler.close()
            self.log.removeHandler(handler)


class Store:
    def __init__(self, path, *, latch_send_failures=True, audit=None):
        self.latch_send_failures = bool(latch_send_failures)
        self.audit = audit
        self.last_finish_warning = None
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, at REAL, input_bound INTEGER, output_bound INTEGER, tokens INTEGER, cost_micro INTEGER, status TEXT, actual_input INTEGER, actual_output INTEGER);
        CREATE INDEX IF NOT EXISTS attempt_time ON attempts(at);
        CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, at REAL);
        CREATE INDEX IF NOT EXISTS seen_time ON seen(at);
        CREATE TABLE IF NOT EXISTS calls(key TEXT PRIMARY KEY, at REAL);
        CREATE TABLE IF NOT EXISTS sends(id INTEGER PRIMARY KEY, at REAL, group_hash TEXT, user_hash TEXT, proactive INTEGER, status TEXT, message_hash TEXT);
        CREATE INDEX IF NOT EXISTS send_time ON sends(at);
        CREATE TABLE IF NOT EXISTS tool_attempts(id INTEGER PRIMARY KEY, at REAL, kind TEXT, cost_micro INTEGER, status TEXT);
        CREATE INDEX IF NOT EXISTS tool_time ON tool_attempts(at);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, msg_id TEXT UNIQUE, project TEXT, prompt TEXT, status TEXT, created REAL, started REAL, ended REAL, pid INTEGER, cost_micro INTEGER, tokens INTEGER, error TEXT, output TEXT);
        CREATE INDEX IF NOT EXISTS task_time ON tasks(created);
        CREATE TABLE IF NOT EXISTS task_notification_epochs(task_id TEXT PRIMARY KEY,epoch INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS automatic_notices(day TEXT,purpose TEXT,scope TEXT,state TEXT NOT NULL,updated REAL,
          PRIMARY KEY(day,purpose,scope));
        ''')
        fp.setup(self.db)
        with self.lock:
            self.db.execute("UPDATE automatic_notices SET state='unknown' WHERE state='pending'")
            if (self.db.execute("SELECT 1 FROM attempts WHERE status='reserved'").fetchone()
                    or (self.latch_send_failures and self.db.execute("SELECT 1 FROM sends WHERE status='pending'").fetchone())):
                self.trip('uncertain_after_restart')
            self.db.execute("UPDATE attempts SET status='unknown' WHERE status='reserved'")
            self.db.execute("UPDATE sends SET status='unknown' WHERE status='pending'")

    def day_start(self,now):
        return self.budget_window(now)[0] if hasattr(self,'budget_window') else day_start(now)

    def close(self):
        self.db.close()

    def get(self, key, default=''):
        with self.lock:
            row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return row[0] if row else default

    def set(self, key, value):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, str(value)))

    def trip(self, reason):
        # Fabula isolates send uncertainty to the originating operation. Its
        # durable dedup/UNKNOWN receipt still prevents replay, while a new
        # message can proceed after the live connection checks succeed.
        if not self.latch_send_failures and reason in ('send_unknown','onebot_preflight_failed'):
            return
        # A trip persists across calendar rollover and normal restart; only CLI reset clears it.
        if not self.get('circuit'):
            self.set('circuit', reason)

    def _warn(self, event, **fields):
        self.last_finish_warning = {'event': event, **fields}
        audit = getattr(self, 'audit', None)
        if audit is not None:
            with contextlib.suppress(Exception):
                audit.write(event, **fields)

    def blocked(self):
        return self.get('circuit') or ('emergency_stop' if self.get('emergency_stop') == '1' else '') or ('paused' if self.get('paused') == '1' else '')

    def claim_notice(self, day, purpose, scope, now, *, eligible=True):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                if self.get('token_notice_day') == day and not self.db.execute(
                        'SELECT 1 FROM automatic_notices WHERE day=? LIMIT 1',(day,)).fetchone():
                    self.db.execute('COMMIT')
                    return None
                state = 'cancelled' if self.blocked() or not eligible else 'pending'
                claimed = self.db.execute('INSERT OR IGNORE INTO automatic_notices VALUES (?,?,?,?,?)',
                    (day,purpose,scope,state,now)).rowcount
                if claimed:
                    self.db.execute("INSERT OR REPLACE INTO meta VALUES ('token_notice_day',?)",(day,))
                self.db.execute('COMMIT')
                return state if claimed else None
            except BaseException:
                self.db.execute('ROLLBACK')
                raise

    def finish_notice(self, day, purpose, scope, state, now):
        with self.lock:
            self.db.execute("UPDATE automatic_notices SET state=?,updated=? WHERE day=? AND purpose=? AND scope=? "
                            "AND state IN ('pending','unknown')",(state,now,day,purpose,scope))

    def dedup(self, keys, now, ttl):
        with self.lock:
            self.db.execute('DELETE FROM seen WHERE at < ?', (now - 172800,))
            if any(self.db.execute('SELECT 1 FROM seen WHERE key=? AND at>?', (key, now - age)).fetchone() for key, age in keys):
                return True
            self.db.executemany('INSERT OR REPLACE INTO seen VALUES (?,?)', [(key, now) for key, _ in keys])
            self.db.execute('DELETE FROM seen WHERE key IN (SELECT key FROM seen ORDER BY at DESC LIMIT -1 OFFSET 20000)')
            self.db.execute('DELETE FROM calls WHERE at < ?', (now - 172800,))
            return False

    def call_allowed(self, key, now, seconds):
        with self.lock:
            row = self.db.execute('SELECT at FROM calls WHERE key=?', (key,)).fetchone()
            if row and now - row[0] < seconds:
                return False
            self.db.execute('INSERT OR REPLACE INTO calls VALUES (?,?)', (key, now))
            return True

    def send_block(self, c, group, user, proactive, now):
        b = c['behavior']
        with self.lock:
            # Includes unknown sends: a timeout must not free quota.
            row = self.db.execute('SELECT MAX(at) FROM sends WHERE group_hash=?', (group,)).fetchone()
            if row[0] is not None and now - row[0] < b['send_cooldown_seconds']:
                return 'send_cooldown', max(0.0, b['send_cooldown_seconds'] - (now - row[0]))
            row = self.db.execute('SELECT MAX(at) FROM sends WHERE group_hash=? AND user_hash=?', (group, user)).fetchone()
            if row[0] is not None and now - row[0] < b['user_cooldown_seconds']:
                return 'user_cooldown', max(0.0, b['user_cooldown_seconds'] - (now - row[0]))
            if proactive:
                grants = fp.credits(self, now, self.day_start)
                row = self.db.execute('SELECT MAX(at) FROM sends WHERE group_hash=? AND proactive=1', (group,)).fetchone()
                if row[0] is not None and now - row[0] < b['proactive_cooldown_seconds']:
                    return 'proactive_cooldown', max(0.0, b['proactive_cooldown_seconds'] - (now - row[0]))
                for since, limit, label in [(now - 60, b['proactive_per_minute'], 'minute'), (self.day_start(now), b['proactive_per_day'] + grants['day_speeches'], 'day')]:
                    count = self.db.execute('SELECT COUNT(*) FROM sends WHERE proactive=1 AND at>=?', (since,)).fetchone()[0]
                    if count >= limit:
                        if label == 'minute':
                            oldest = self.db.execute('SELECT MIN(at) FROM sends WHERE proactive=1 AND at>=?', (since,)).fetchone()[0]
                            return 'proactive_quota', max(0.0, (oldest or now) + 60 - now)
                        return 'proactive_quota', max(0.0, self.day_start(now) + 86400 - now)
            return '', 0.0

    def send_allowed(self, c, group, user, proactive, now):
        return self.send_block(c, group, user, proactive, now)[0]

    def recent_send(self, group, user, now, seconds):
        with self.lock:
            return bool(self.db.execute(
                "SELECT 1 FROM sends WHERE group_hash=? AND user_hash=? AND status='sent' AND at>=? LIMIT 1",
                (group, user, now - seconds)).fetchone())

    def reserve(self, c, input_bound, now, allow_immediate=False, output_bound=None, *, input_token_bound=None):
        out = c['model']['max_output_tokens'] if output_bound is None else output_bound
        if not isinstance(out,int) or isinstance(out,bool) or not 1<=out<=c['model']['max_output_tokens']:
            raise ValueError('Invalid output reservation')
        input_tokens = input_bound if input_token_bound is None else input_token_bound
        if type(input_tokens) is not int or input_tokens < 1:
            raise ValueError('Invalid input token reservation')
        budget = c['budget']
        cost = math.ceil((input_tokens * budget['input_usd_per_million_ceiling'] + out * budget['output_usd_per_million_ceiling']) * budget['price_safety_factor'])
        tokens = input_tokens + out
        with self.lock:
            if self.blocked():
                return None, self.blocked(), 0.0
            last = float(self.get('last_clock', '0'))
            if now < last - 30:
                self.trip('clock_moved_backwards')
                return None, 'clock_moved_backwards', 0.0
            if now < last:
                # Tolerate modest NTP rollback (<=30s) without regressing last_clock.
                self._warn('clock_rollback_tolerated', rollback_seconds=round(last - now, 3))
            else:
                self.set('last_clock', now)
            if input_bound > max(int(c['model'].get('max_payload_bytes') or 0),
                                 int(c['model']['max_input_tokens'] or 0)):
                return None, 'input_limit', 0.0
            start=(c['_budget_window'](now)[0] if c.get('_budget_window') else self.day_start(now))
            grants = fp.credits(self, now, lambda value:start)
            retry, reason = 0.0, ''
            for since, rlimit, tlimit, label in [
                (now - 3600, budget['requests_per_hour'] + grants['hour_requests'], budget['tokens_per_hour'] + grants['hour_tokens'], 'hour'),
                (start, budget['requests_per_day'] + grants['day_requests'], budget['tokens_per_day'] + grants['day_tokens'], 'day'),
            ]:
                n, t = self.db.execute('SELECT COUNT(*),COALESCE(SUM(tokens),0) FROM attempts WHERE at>=?', (since,)).fetchone()
                if n + 1 > rlimit or (t + tokens > tlimit and not (c.get('_central_budget') and label=='day')):
                    reason = ('local_'+label+'_request_safety_limit' if n+1>rlimit else 'local_hour_token_safety_limit') if c.get('_central_budget') else 'budget_requests_or_tokens'
                    if label == 'hour':
                        oldest = self.db.execute('SELECT MIN(at) FROM attempts WHERE at>=?', (since,)).fetchone()[0]
                        retry = max(retry, max(0.0, (oldest or now) + 3600 - now))
                    else:
                        retry = max(retry, max(0.0, self.day_start(now) + 86400 - now))
            if reason:
                # Ordinary quota exhaustion is a computed throttle, never a permanent circuit.
                self.set('throttle_reason', reason)
                self.set('throttle_until', now + retry)
                return None, reason, retry
            m = self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tool_attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tasks WHERE created>=?', (self.day_start(now),)).fetchone()[0]
            if m + cost > int(budget['daily_usd'] * 1_000_000) + grants['day_cost']:
                if not c.get('_central_budget'):self.trip('budget_cost')
                return None, 'local_cost_safety_limit' if c.get('_central_budget') else 'budget_cost', 0.0
            latest = self.db.execute('SELECT MAX(at) FROM attempts').fetchone()[0]
            if not allow_immediate and latest is not None and now - latest < c['behavior']['request_gap_seconds']:
                return None, 'request_gap', max(0.0, c['behavior']['request_gap_seconds'] - (now - latest))
            self.set('throttle_reason', '')
            self.set('throttle_until', 0)
            cur = self.db.execute('INSERT INTO attempts(at,input_bound,output_bound,tokens,cost_micro,status) VALUES (?,?,?,?,?,?)', (now, input_tokens, out, tokens, cost, 'reserved'))
            return cur.lastrowid, '', 0.0

    def reserve_tool(self, c, kind, now):
        s = c['search']
        cost = math.ceil(s['price_usd_per_request'] * 1_000_000 * c['budget']['price_safety_factor'])
        with self.lock:
            if self.blocked():
                return None, self.blocked(), 0.0
            retry, reason = 0.0, ''
            frequency_limits=[] if c.get('_search_frequency_unlimited') else [(now - 3600, s['per_hour'], 'hour'), (self.day_start(now), s['per_day'], 'day')]
            for since, limit, label in frequency_limits:
                n = self.db.execute("SELECT COUNT(*) FROM tool_attempts WHERE at>=?", (since,)).fetchone()[0]
                if n + 1 > limit:
                    reason = 'search_quota'
                    if label == 'hour':
                        oldest = self.db.execute("SELECT MIN(at) FROM tool_attempts WHERE at>=?", (since,)).fetchone()[0]
                        retry = max(retry, max(0.0, (oldest or now) + 3600 - now))
                    else:
                        retry = max(retry, max(0.0, self.day_start(now) + 86400 - now))
            if reason:
                self.set('throttle_reason', reason)
                self.set('throttle_until', now + retry)
                return None, reason, retry
            m = self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tool_attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tasks WHERE created>=?', (self.day_start(now),)).fetchone()[0]
            if m + cost > int(c['budget']['daily_usd'] * 1_000_000) + fp.credits(self, now, self.day_start)['day_cost']:
                # With the central ledger, cost exhaustion is a recoverable
                # throttle, not a permanent circuit. Only standalone mode trips.
                if c.get('_central_budget'):
                    retry=max(0.0, self.day_start(now) + 86400 - now)
                    self.set('throttle_reason', 'local_cost_safety_limit')
                    self.set('throttle_until', now + retry)
                    return None, 'local_cost_safety_limit', retry
                self.trip('budget_cost')
                return None, 'budget_cost', 0.0
            cur = self.db.execute("INSERT INTO tool_attempts(at,kind,cost_micro,status) VALUES (?,?,?,'reserved')", (now, kind, cost))
            return cur.lastrowid, '', 0.0

    def finish_tool(self, attempt, status):
        with self.lock:
            self.db.execute('UPDATE tool_attempts SET status=? WHERE id=?', (status, attempt))

    def cancel_tool(self, attempt):
        """Drop a reservation that never reached the provider."""
        with self.lock:
            self.db.execute("DELETE FROM tool_attempts WHERE id=? AND status='reserved'", (attempt,))

    def daily_cost(self, now):
        with self.lock:
            m = self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tool_attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            m += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tasks WHERE created>=?', (self.day_start(now),)).fetchone()[0]
            return m

    def can_reserve_task(self, c, cost_micro, now):
        return self.daily_cost(now) + cost_micro <= int(c['budget']['daily_usd'] * 1_000_000)

    def task_by_msg(self, msg_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM tasks WHERE msg_id=?', (msg_id,)).fetchone()
            return dict(zip([d[0] for d in self.db.execute('SELECT * FROM tasks LIMIT 0').description], row)) if row else None

    def task_get(self, task_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            return dict(zip([d[0] for d in self.db.execute('SELECT * FROM tasks LIMIT 0').description], row)) if row else None

    def task_create(self, task_id, msg_id, project, prompt, cost_micro, now):
        with self.lock:
            self.db.execute("INSERT INTO tasks(id,msg_id,project,prompt,status,created,cost_micro,tokens) VALUES (?,?,?,?,'queued',?,?,0)",
                            (task_id, msg_id, project, prompt, now, cost_micro))
            self.db.execute('INSERT OR REPLACE INTO task_notification_epochs VALUES (?,?)',
                            (task_id,int(self.get('notification_epoch','0'))))

    def task_update(self, task_id, **fields):
        allowed = {'status', 'started', 'ended', 'pid', 'tokens', 'error', 'output'}
        with self.lock:
            for k, v in fields.items():
                if k in allowed:
                    self.db.execute(f'UPDATE tasks SET {k}=? WHERE id=?', (v, task_id))

    def task_next(self):
        with self.lock:
            row = self.db.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return None
            cols = [d[0] for d in self.db.execute('SELECT * FROM tasks LIMIT 0').description]
            return dict(zip(cols, row))

    def task_queued_count(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM tasks WHERE status='queued'").fetchone()[0]

    def task_running(self):
        with self.lock:
            row = self.db.execute("SELECT * FROM tasks WHERE status='running' LIMIT 1").fetchone()
            if not row:
                return None
            cols = [d[0] for d in self.db.execute('SELECT * FROM tasks LIMIT 0').description]
            return dict(zip(cols, row))

    def task_recover(self):
        with self.lock:
            self.db.execute("UPDATE tasks SET status='interrupted', ended=?, error='controller_restart' WHERE status IN ('queued','starting','running')", (time.time(),))

    def task_cancel(self, task_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not row:
                return None
            cols = [d[0] for d in self.db.execute('SELECT * FROM tasks LIMIT 0').description]
            task = dict(zip(cols, row))
            if task['status'] in ('queued',):
                self.db.execute("UPDATE tasks SET status='cancelled', ended=?, error='cancelled' WHERE id=?", (time.time(), task_id))
                task['status'] = 'cancelled'
            return task

    def finish(self, c, attempt, usage, status='complete'):
        if status not in ('complete', 'truncated', 'incomplete'):
            raise ValueError('Invalid attempt finish status')
        with self.lock:
            row = self.db.execute('SELECT input_bound,output_bound,tokens,cost_micro FROM attempts WHERE id=?', (attempt,)).fetchone()
            if row is None:
                return False
            self.last_finish_warning = None
            i = usage.get('prompt_tokens') if isinstance(usage, dict) else None
            o = usage.get('completion_tokens') if isinstance(usage, dict) else None
            total = usage.get('total_tokens') if isinstance(usage, dict) else None
            if not isinstance(usage, dict) or (i is None and o is None and total is None):
                # Some custom OpenAI-compatible gateways omit usage chunks even with
                # stream_options; charge the conservative reservation estimate and warn
                # instead of permanently tripping the global circuit.
                b = c['budget']
                est_tokens = row[2] if isinstance(row[2], int) and row[2] > 0 else (row[0] + row[1])
                est_cost = row[3] if isinstance(row[3], int) and row[3] >= 0 else math.ceil(
                    (row[0] * b['input_usd_per_million_ceiling'] + row[1] * b['output_usd_per_million_ceiling']) * b['price_safety_factor']
                )
                self.db.execute(
                    "UPDATE attempts SET status=?,tokens=?,cost_micro=? WHERE id=?",
                    (status, est_tokens, est_cost, attempt),
                )
                self._warn(
                    'usage_warning',
                    reason='usage_missing_estimated',
                    attempt=attempt,
                    estimated_tokens=est_tokens,
                    estimated_cost_micro=est_cost,
                )
                return True
            if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (i, o, total)) or total < i + o:
                self.db.execute("UPDATE attempts SET status='unknown' WHERE id=?", (attempt,))
                self.trip('usage_invalid')
                return False
            # Providers such as Gemini count internal thinking tokens in total_tokens
            # without adding them to completion_tokens; charge all output-side tokens.
            extra_output = total - i - o
            billed_output = total - i
            b = c['budget']
            cost = math.ceil((i * b['input_usd_per_million_ceiling'] + billed_output * b['output_usd_per_million_ceiling']) * b['price_safety_factor'])
            # Always bill actual reported consumption; never hide reported overspend.
            self.db.execute("UPDATE attempts SET status=?,tokens=?,cost_micro=?,actual_input=?,actual_output=? WHERE id=?", (status, total, cost, i, billed_output, attempt))
            model_cfg = c.get('model') or {}
            provider = (provider_profiles.provider_for_base(model_cfg.get('base_url', ''))
                        or str(model_cfg.get('provider') or 'custom'))
            caps = provider_profiles.capabilities(provider, model_cfg.get('name', ''))
            thinking_cap = 24576 if caps.get('default_thinking') else 4096
            if i > row[0] or o > row[1] or (extra_output > 0 and billed_output > max(row[1], thinking_cap)):
                self._warn(
                    'usage_warning',
                    reason='usage_exceeds_reservation',
                    attempt=attempt,
                    input_tokens=i,
                    input_bound=row[0],
                    output_tokens=o,
                    output_bound=row[1],
                    billed_output=billed_output,
                    thinking_cap=thinking_cap,
                    total_tokens=total,
                )
            return True

    def failed(self, attempt):
        with self.lock:
            self.db.execute("UPDATE attempts SET status='unknown' WHERE id=?", (attempt,))

    def new_send(self, group, user, proactive, now):
        with self.lock:
            return self.db.execute("INSERT INTO sends(at,group_hash,user_hash,proactive,status) VALUES (?,?,?,?,'pending')", (now, group, user, int(proactive))).lastrowid

    def sent(self, sid, mid):
        with self.lock:
            self.db.execute("UPDATE sends SET status='sent',message_hash=? WHERE id=?", (digest(mid), sid))

    def send_failed(self, sid):
        with self.lock:
            self.db.execute("UPDATE sends SET status='failed' WHERE id=?", (sid,))

    def is_reply_to_self(self, mid):
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM sends WHERE message_hash=? AND status='sent' UNION SELECT 1 FROM local_receipts WHERE message_hash=?", (digest(mid), digest(mid))).fetchone())

    def stats(self, now):
        with self.lock:
            result = {'circuit': self.get('circuit'), 'paused': self.get('paused') == '1',
                      'send_failure_global_circuit': self.latch_send_failures}
            for label, since in [('hour', now - 3600), ('day', self.day_start(now))]:
                n, tokens, cost, ai, ao = self.db.execute('SELECT COUNT(*),COALESCE(SUM(tokens),0),COALESCE(SUM(cost_micro),0),COALESCE(SUM(actual_input),0),COALESCE(SUM(actual_output),0) FROM attempts WHERE at>=?', (since,)).fetchone()
                tn, tc = self.db.execute('SELECT COUNT(*),COALESCE(SUM(cost_micro),0) FROM tool_attempts WHERE at>=?', (since,)).fetchone()
                tk = self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tasks WHERE created>=?', (since,)).fetchone()[0]
                result[label] = {'http_attempts': n, 'charged_or_reserved_tokens': tokens, 'conservative_cost_usd': (cost + tc + tk) / 1_000_000, 'reported_input_tokens': ai, 'reported_output_tokens': ao, 'search_fetch_attempts': tn, 'search_fetch_cost_usd': tc / 1_000_000, 'task_cost_usd': tk / 1_000_000}
            result['unknown_attempts'] = self.db.execute("SELECT COUNT(*) FROM attempts WHERE status IN ('unknown','reserved')").fetchone()[0]
            result['throttle_reason'] = self.get('throttle_reason')
            result['throttle_until'] = float(self.get('throttle_until', '0'))
            return result

    def remaining(self, c, now):
        b, s = c['budget'], c['search']
        out = {}
        with self.lock:
            grants = fp.credits(self, now, self.day_start)
            out['chat_grant_allowances'] = grants
            for label, since, rlim, tlim in [
                ('hour', now - 3600, b['requests_per_hour'] + grants['hour_requests'], b['tokens_per_hour'] + grants['hour_tokens']),
                ('day', self.day_start(now), b['requests_per_day'] + grants['day_requests'], b['tokens_per_day'] + grants['day_tokens']),
            ]:
                n, t = self.db.execute('SELECT COUNT(*),COALESCE(SUM(tokens),0) FROM attempts WHERE at>=?', (since,)).fetchone()
                out[label + '_requests_remaining'] = max(0, rlim - n)
                out[label + '_tokens_remaining'] = max(0, tlim - t)
            cost = self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            cost += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tool_attempts WHERE at>=?', (self.day_start(now),)).fetchone()[0]
            cost += self.db.execute('SELECT COALESCE(SUM(cost_micro),0) FROM tasks WHERE created>=?', (self.day_start(now),)).fetchone()[0]
            out['cost_remaining_usd'] = round(max(0.0, b['daily_usd'] + grants['day_cost'] / 1_000_000 - cost / 1_000_000), 6)
            out['search_frequency_limited']=not bool(c.get('_search_frequency_unlimited'))
            for label, since, lim in [('hour', now - 3600, s['per_hour']), ('day', self.day_start(now), s['per_day'])]:
                n = self.db.execute('SELECT COUNT(*) FROM tool_attempts WHERE at>=?', (since,)).fetchone()[0]
                out['search_' + label + '_remaining'] = None if c.get('_search_frequency_unlimited') else max(0, lim - n)
            used_sends = self.db.execute('SELECT COUNT(*) FROM sends WHERE proactive=1 AND at>=?', (self.day_start(now),)).fetchone()[0]
            out['proactive_day_speeches_remaining'] = max(0, c['behavior']['proactive_per_day'] + grants['day_speeches'] - used_sends)
            until = float(self.get('throttle_until', '0'))
            out['throttle_reason'] = self.get('throttle_reason')
            out['throttle_until'] = until
            out['throttle_until_local'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(until)) if until > now else ''
            return out

    def prune(self, now):
        with self.lock:
            self.db.execute('DELETE FROM attempts WHERE at<?', (now - 8 * 86400,))
            self.db.execute('DELETE FROM sends WHERE at<?', (now - 8 * 86400,))
            self.db.execute('DELETE FROM local_receipts WHERE at<?', (now - 8 * 86400,))
