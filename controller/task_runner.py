"""Bounded headless DSH task runner and atomic private JSON writer."""
from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import math
import os
import pathlib
import re
import subprocess
import threading
import time

from config_loader import ROOT, digest, read_json


def write_private(path, value):
    path = pathlib.Path(path)
    tmp = path.with_suffix('.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class TaskManager:
    """One bounded DSH headless task at a time; persistent IDs, no auto-resume."""

    def __init__(self, c, store, audit, sender, clock=time.time, budget=None):
        self.c, self.store, self.audit, self.sender = c, store, audit, sender
        self.clock = clock
        self.budget = budget
        self.thread = None
        self.stopping = threading.Event()
        self.notify = threading.Event()
        self.current = None
        self.cancel_event = None
        self.lock = threading.Lock()

    def start(self):
        if not self.c['admin']['tasks']['enabled']:
            return
        self.store.task_recover()
        self.thread = threading.Thread(target=self.worker, name='dsh-task', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self._cancel_current()
        self.notify.set()
        if self.thread:
            self.thread.join(5)

    def submit(self, project, prompt, msg_id, route=None):
        if not self.c['admin']['tasks']['enabled']:
            return None, 'disabled'
        existing = self.store.task_by_msg(msg_id)
        if existing:
            return existing['id'], 'duplicate'
        if self.store.task_queued_count() >= self.c['admin']['tasks']['queue_limit']:
            return None, 'queue_full'
        if not pathlib.Path(project).is_dir() or len(prompt.encode('utf-8')) > 16384:
            return None, 'invalid_project_or_prompt'
        cost = math.ceil(self.c['admin']['tasks']['max_usd_per_task'] * 1_000_000)
        with self.store.lock:
            existing = self.store.task_by_msg(msg_id)
            if existing:
                return existing['id'], 'duplicate'
            if self.store.task_queued_count() >= self.c['admin']['tasks']['queue_limit']:
                return None, 'queue_full'
            if self.store.blocked():
                return None, self.store.blocked()
            if not self.store.can_reserve_task(self.c, cost, self.clock()):
                return None, 'budget'
            task_id = 'T' + time.strftime('%Y%m%d%H%M%S', time.localtime(self.clock())) + os.urandom(4).hex()
            self.store.task_create(task_id, msg_id, project, prompt, cost, self.clock())
            if route:
                self.store.db.execute('INSERT OR REPLACE INTO task_routes VALUES (?,?,?)', (task_id, *route))
        self.audit.write('task_queued', task=task_id, project=digest(project))
        self.notify.set()
        return task_id, 'queued'

    def cancel(self, task_id):
        task = self.store.task_get(task_id)
        if not task:
            return None, 'not_found'
        if task['status'] == 'queued':
            self.store.task_cancel(task_id)
            self._report(task_id, 'cancelled', 'queued task cancelled')
            return task_id, 'cancelled'
        with self.lock:
            if self.current and self.current['id'] == task_id:
                self._cancel_current()
                return task_id, 'cancelling'
        return task_id, task['status']

    def _cancel_current(self):
        if self.cancel_event:
            self.cancel_event.set()

    def _kill(self, proc):
        try:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass

    def delivery_text(self, task_id):
        with self.store.lock:
            rows = self.store.db.execute('SELECT stage,channel,status FROM task_deliveries WHERE task_id=? ORDER BY updated', (task_id,)).fetchall()
        return '；'.join('/'.join(row) for row in rows) or '尚无投递记录'

    def _budget_finish(self, reservation_id, status, tokens, requests):
        """Settle observed DSH usage; ambiguous stops keep the reservation counted."""
        if self.budget is None or not reservation_id:
            return
        try:
            if status in ('done', 'failed') and requests > 0 and tokens >= 0:
                self.budget.budget_settle(reservation_id,
                                          {'total_tokens': int(tokens),
                                           'dsh_requests': int(requests)})
            else:
                self.budget.budget_unknown(reservation_id)
        except Exception:
            with contextlib.suppress(Exception):
                self.budget.budget_unknown(reservation_id)

    def _deliver_once(self, task_id, stage, channel, send):
        with self.store.lock:
            epoch = self.store.db.execute('SELECT epoch FROM task_notification_epochs WHERE task_id=?', (task_id,)).fetchone()
            stale = (int(epoch[0]) if epoch else 0) != int(self.store.get('notification_epoch', '0'))
            blocked = self.c['mode'] != 'live' or self.stopping.is_set() or self.store.blocked() or stale
            state = 'cancelled' if blocked else 'pending'
            claimed = self.store.db.execute("INSERT OR IGNORE INTO task_deliveries VALUES (?,?,?,?,'',?)", (task_id, stage, channel, state, self.clock())).rowcount
        if not claimed or blocked:
            return False
        try:
            mid = send()
            if not mid:
                raise RuntimeError('missing_receipt')
            state = 'delivered'
        except Exception:
            mid = ''
            state = 'unknown'
            self.audit.write('task_delivery_unknown', task=task_id, stage=stage, channel=channel)
        with self.store.lock:
            self.store.db.execute('UPDATE task_deliveries SET status=?,message_id=?,updated=? WHERE task_id=? AND stage=? AND channel=?',
                                  (state, str(mid), self.clock(), task_id, stage, channel))
        return state == 'delivered'

    def _report(self, task_id, status, detail):
        # Persist before IO. pending after a crash and unknown after timeout are never
        # automatically resent; execution state is independent from delivery state.
        text = f'[任务 {task_id}] {status}\n{detail}'[:1500]
        self._deliver_once(task_id, status, 'private', lambda: self.sender.send_private_text(self.c['admin']['admin_qq'], text))
        with self.store.lock:
            route = self.store.db.execute('SELECT group_id FROM task_routes WHERE task_id=?', (task_id,)).fetchone()
            delivered = self.store.db.execute("SELECT status FROM task_deliveries WHERE task_id=? AND stage=? AND channel='private'", (task_id, status)).fetchone()
        private_ok = bool(delivered and delivered[0] in ('delivered', 'confirmed'))
        if route:
            label = {'done': '执行完成', 'failed': '执行失败', '已开始': '执行中', 'cancelled': '已取消', 'timeout': '执行超时',
                   'token_limit': '已达任务限额', 'output_limit': '输出超限', 'metering_failed': '计量异常，已停止',
                   'needs_input': '需要补充信息', 'result_unverified': '完成状态待核实'}.get(status, status)
            detail_label = '；详细通知已私聊' if private_ok else '；私聊投递待确认，可查询任务状态'
            def send():
                mid = self.sender.send(route[0], f'任务 {task_id}：{label}{detail_label}。')
                with self.store.lock:
                    self.store.db.execute('INSERT OR REPLACE INTO local_receipts VALUES (?,?)', (digest(mid), self.clock()))
                return mid
            self._deliver_once(task_id, status, 'group', send)

    def _redact(self, value):
        value = re.sub(r'sk-[A-Za-z0-9_-]+', '[REDACTED]', value)
        value = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', value)
        value = re.sub(r'\b[0-9a-fA-F]{32,}\b', '[REDACTED]', value)
        return value

    def _tokens(self, lines):
        total, requests = 0, 0
        for line in lines:
            try:
                obj = json.loads(line)
            except (ValueError, TypeError):
                continue
            # DSH v44.7 JSON step_end is aggregate usage, including retries. Sum steps once.
            if obj.get('type') == 'status' and obj.get('phase') == 'step_end':
                usage = obj.get('usage')
                if isinstance(usage, dict):
                    n = usage.get('totalTokens', usage.get('inputTokens', 0) + usage.get('outputTokens', 0))
                    if isinstance(n, int) and n >= 0:
                        total += n
                        requests += 1
            elif obj.get('type') == 'step' and isinstance(obj.get('totalTokens'), int):
                total += obj['totalTokens']
                requests += 1
        return total, requests

    def _outcome(self, final, lines, prompt):
        try:
            value = json.loads(final)
        except (ValueError, TypeError):
            return 'result_unverified', final
        if not isinstance(value, dict) or not isinstance(value.get('summary'), str):
            return 'result_unverified', final
        summary = value['summary'].strip()
        if value.get('status') == 'needs_input':
            return 'needs_input', summary
        if value.get('status') == 'failed':
            return 'failed', summary
        evidence = value.get('evidence')
        if value.get('status') != 'completed' or not summary or not isinstance(evidence, list) or not evidence or not all(isinstance(x, str) and x.strip() for x in evidence):
            return 'result_unverified', summary or final
        tools = []
        for line in lines:
            with contextlib.suppress(ValueError, TypeError):
                item = json.loads(line)
                if isinstance(item, dict) and item.get('type') == 'tool_result' and item.get('status') == 'completed':
                    tools.append(item)
        if re.search(r'修改|改一下|修复|删除|安装|执行|写入', prompt) and not tools:
            return 'result_unverified', summary
        return 'done', summary + '\n执行证据：' + '；'.join(evidence[:5])

    def worker(self):
        while not self.stopping.is_set():
            task = self.store.task_next()
            if not task:
                self.notify.wait(0.5)
                self.notify.clear()
                continue
            if self.store.get('emergency_stop') == '1':
                self.store.task_cancel(task['id'])
                continue
            try:
                self._run(task)
            except Exception:
                self.store.task_update(task['id'], status='failed', ended=self.clock(), error='task_runner_configuration_error')
                self._report(task['id'], '失败', '任务启动配置或计量初始化失败；未声称执行完成。')
                self.current = None
                self.cancel_event = None
            self.store.prune(self.clock())

    def _run(self, task):
        self.current = task
        self.cancel_event = threading.Event()
        self.store.task_update(task['id'], status='starting', started=self.clock())
        self.audit.write('task_started', task=task['id'])
        settings = self.c['admin']['tasks']
        dsh = pathlib.Path(str(settings.get('dsh_cmd', '')))
        if not dsh.is_file():
            self.store.task_update(task['id'], status='failed', ended=self.clock(), error='dsh_missing')
            self._report(task['id'], '失败', 'DSH headless 入口不存在，未执行。')
            self.current = None
            return
        cmd = ['cmd', '/c', str(dsh), 'headless', '--json', '-'] if dsh.suffix.lower() in ('.cmd', '.bat') else [str(dsh), 'headless', '--json', '-']
        task_env = dict(os.environ)
        guard_path = None
        if settings.get('guard_required', False):
            # Pin the audited DSH implementation; a changed installation needs re-audit.
            base = dsh.parents[4]
            asar = base / 'resources/app.asar'
            expected = settings.get('dsh_asar_sha256')
            actual = ''
            if asar.is_file():
                with asar.open('rb') as source:
                    actual = hashlib.file_digest(source, 'sha256').hexdigest()
            if not expected or actual != expected:
                self.store.task_update(task['id'], status='failed', ended=self.clock(), error='dsh_version_requires_audit')
                self._report(task['id'], '失败', 'DSH 安装已变化或未固定版本，未调用模型；需重新核对计量接入。')
                self.current = None
                return
            guard_path = pathlib.Path(self.c['state_directory']) / ('guard-' + task['id'] + '.json')
            b = self.c['budget']
            write_private(guard_path, {'max_requests': settings['max_requests'], 'max_tokens': settings['max_tokens'],
                                      'max_cost_micro': math.ceil(settings['max_usd_per_task'] * 1_000_000),
                                      'input_price': b['input_usd_per_million_ceiling'], 'output_price': b['output_usd_per_million_ceiling'], 'factor': b['price_safety_factor']})
            task_env.update(ELECTRON_RUN_AS_NODE='1', QQ_DSH_GUARD=str(guard_path))
            task_env['NODE_OPTIONS'] = (task_env.get('NODE_OPTIONS', '') + ' --import=' + (ROOT / 'dsh_budget_guard.mjs').as_uri()).strip()
            cmd = [str(base / 'DeepSeek Harness.exe'), '--import', (ROOT / 'dsh_budget_guard.mjs').as_uri(), '--expose-internals',
                   str(base / 'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'), 'headless', '--json', '-']
        def cleanup_guard_files():
            if guard_path is None:
                return
            for path in (
                guard_path,
                pathlib.Path(str(guard_path) + '.meter.json'),
                pathlib.Path(str(guard_path) + '.loaded'),
            ):
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)

        lines = collections.deque(maxlen=400)
        started = self.clock()
        proc = None
        reservation = None
        if self.budget is not None:
            # Reserve before the DSH subprocess can make any model request.
            try:
                reserved = self.budget.budget_begin(
                    estimated_tokens=max(1, int(settings.get('max_tokens') or 1)),
                    call_id='dsh:' + task['id'], task_id=task['id'],
                    source='dsh_controller', detail={'path': 'dsh.headless'})
                reservation = (reserved or {}).get('id')
                if not reservation:
                    raise RuntimeError('budget_reservation_missing')
                self.budget.budget_start(reservation)
            except Exception:
                if reservation:
                    with contextlib.suppress(Exception):
                        # The server may have committed start before its reply
                        # was lost. Retain the reservation as pending, never refund.
                        self.budget.budget_unknown(reservation)
                cleanup_guard_files()
                self.store.task_update(task['id'], status='failed', ended=self.clock(),
                                       error='budget_unavailable')
                self._report(task['id'], '失败', '共享预算预留或启动失败，未调用模型。')
                self.current = None
                return
        try:
            proc = subprocess.Popen(cmd, cwd=task['project'], env=task_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
            try:
                prompt = task['prompt']
                if guard_path:
                    prompt += '\n控制器最终回报协议：最后的回答必须是一个 JSON 对象，status 为 completed、needs_input 或 failed，summary 写实际结果或需追问的问题，evidence 为来自实际执行结果的简短证据字符串列表。没有完成不要写 completed；需要补充信息用 needs_input。不得编造工具结果。'
                proc.stdin.write(prompt)
                proc.stdin.close()
            except Exception:
                pass
            self.store.task_update(task['id'], pid=proc.pid, status='running')
            self._report(task['id'], '已开始', f"项目 {task['project']}\n任务 {self._redact(task['prompt'][:80])}")

            bytes_read = [0]
            live_tokens = [0]
            live_requests = [0]
            final_holder = ['']
            output_exceeded = threading.Event()
            line_lock = threading.Lock()
            def reader(stream):
                while True:
                    line = stream.readline(settings['max_output_bytes'] + 1)
                    if not line:
                        return
                    stripped = line.rstrip('\n')
                    parsed_obj = None
                    with contextlib.suppress(ValueError, TypeError):
                        candidate = json.loads(stripped)
                        if isinstance(candidate, dict):
                            parsed_obj = candidate
                    with line_lock:
                        bytes_read[0] += len(line.encode('utf-8'))
                        if bytes_read[0] > settings['max_output_bytes']:
                            output_exceeded.set()
                            return
                        lines.append(stripped)
                        if parsed_obj is not None:
                            kind = parsed_obj.get('type')
                            if kind == 'final':
                                final_holder[0] = parsed_obj.get('text') or ''
                            elif kind == 'status' and parsed_obj.get('phase') == 'step_end':
                                usage = parsed_obj.get('usage')
                                if isinstance(usage, dict):
                                    n = usage.get('totalTokens', usage.get('inputTokens', 0) + usage.get('outputTokens', 0))
                                    if isinstance(n, int) and not isinstance(n, bool) and n >= 0:
                                        live_tokens[0] += n
                                        live_requests[0] += 1
                            elif kind == 'step' and isinstance(parsed_obj.get('totalTokens'), int) and not isinstance(parsed_obj.get('totalTokens'), bool) and parsed_obj['totalTokens'] >= 0:
                                live_tokens[0] += parsed_obj['totalTokens']
                                live_requests[0] += 1
            ts = [threading.Thread(target=reader, args=(proc.stdout,), daemon=True), threading.Thread(target=reader, args=(proc.stderr,), daemon=True)]
            for t in ts:
                t.start()
            status = None
            custom_token_counter = type(self)._tokens is not TaskManager._tokens
            while True:
                if self.cancel_event.is_set() or self.stopping.is_set():
                    self._kill(proc)
                    status = 'cancelled'
                    break
                if output_exceeded.is_set():
                    self._kill(proc)
                    status = 'output_limit'
                    break
                if self.clock() - started > settings['timeout_seconds']:
                    self._kill(proc)
                    status = 'timeout'
                    break
                if proc.poll() is not None:
                    status = 'done' if proc.returncode == 0 else 'failed'
                    break
                with line_lock:
                    snapshot = list(lines)
                    cur_tokens, cur_requests = live_tokens[0], live_requests[0]
                if custom_token_counter:
                    cur_tokens, cur_requests = self._tokens(snapshot)
                if cur_tokens > settings['max_tokens'] or cur_requests > settings['max_requests']:
                    self._kill(proc)
                    status = 'token_limit'
                    break
                time.sleep(0.5)
            for t in ts:
                t.join(1)
            with line_lock:
                snapshot = list(lines)
                tokens, requests = live_tokens[0], live_requests[0]
                final = final_holder[0]
            if custom_token_counter:
                tokens, requests = self._tokens(snapshot)
            if output_exceeded.is_set():
                status = 'output_limit'
            if guard_path:
                metered = pathlib.Path(str(guard_path) + '.meter.json')
                meter = read_json(metered) if metered.exists() else {'requests': 0, 'tokens': 0, 'cost_micro': 0}
                requests = meter['requests']
                if status == 'done' and (not pathlib.Path(str(guard_path) + '.loaded').exists() or not requests):
                    status = 'metering_failed'
                with self.store.lock:
                    self.store.db.execute('INSERT OR REPLACE INTO task_metrics VALUES (?,?)', (task['id'], requests))
            if not final:
                for line in snapshot:
                    try:
                        value = json.loads(line)
                        if isinstance(value, dict) and value.get('type') == 'final':
                            final = value.get('text') or ''
                    except (ValueError, TypeError, AttributeError):
                        pass
            if guard_path and status == 'done' and not final:
                status = 'failed'
            if guard_path and status == 'done':
                status, final = self._outcome(final, snapshot, task['prompt'])
            output = self._redact(final or '\n'.join(snapshot[-12:]))[-1200:]
            self._budget_finish(reservation, status, tokens, requests)
            reservation = None
            self.store.task_update(task['id'], status=status, ended=self.clock(), tokens=tokens, output=output[:4000], error='' if status == 'done' else status)
            self.audit.write('task_finished', task=task['id'], status=status, tokens=tokens)
            self._report(task['id'], status, f'耗时 {int(self.clock()-started)} 秒，观测 Token {tokens}\n{output[-700:]}')
        except Exception:
            if proc is not None:
                self._kill(proc)
            self._budget_finish(reservation, 'unknown', 0, 0)
            reservation = None
            self.store.task_update(task['id'], status='failed', ended=self.clock(), error='task_runner_error')
            self._report(task['id'], '失败', '任务进程启动或运行失败，详情已过滤。')
        finally:
            if reservation is not None:
                self._budget_finish(reservation, 'unknown', 0, 0)
            if proc is not None:
                if proc.poll() is None:
                    self._kill(proc)
                with contextlib.suppress(Exception):
                    proc.wait(timeout=5)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    with contextlib.suppress(Exception):
                        stream.close()
            cleanup_guard_files()
            self.current = None
            self.cancel_event = None
