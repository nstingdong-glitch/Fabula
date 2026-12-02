"""OpenAI-compatible LLM transport client and search/fetch clients."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid

import model_client
import provider_profiles
import research
from config_loader import local_url
from unified_runtime import RuntimeBlocked

IMAGE_TOKENS_PER_FRAME = 1200


def image_payload_stats(messages):
    """Return (estimated image bytes, content digests) without logging pixels.

    Providers bill images by tiles/resolution, not by Base64 characters. The
    byte count and digests describe transport size and image provenance.
    """
    total, digests = 0, []
    try:
        for message in messages or []:
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get('type') != 'image_url':
                    continue
                url = ((part.get('image_url') or {}).get('url') or '')
                if not isinstance(url, str):
                    continue
                if url.startswith('data:') and ',' in url:
                    encoded = url.split(',', 1)[1]
                    total += max(0, len(encoded) * 3 // 4)
                    digests.append(hashlib.sha256(encoded.encode()).hexdigest()[:16])
                elif url:
                    total += 0
                    digests.append(hashlib.sha256(url.encode()).hexdigest()[:16])
    except (TypeError, ValueError, AttributeError):
        return total, digests
    return total, digests


def estimate_model_input_tokens(messages, tool_schema_bytes=0):
    """Use the shared budget's conservative estimate for text and vision frames."""
    stripped = []
    image_count = 0
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get('content'), list):
            stripped.append(message)
            continue
        parts = []
        for part in message['content']:
            image = part.get('image_url') if isinstance(part, dict) and part.get('type') == 'image_url' else None
            if isinstance(image, dict) and isinstance(image.get('url'), str) and image['url']:
                part = dict(part, image_url=dict(image, url='<image>'))
                image_count += 1
            parts.append(part)
        stripped.append(dict(message, content=parts))
    chars = len(json.dumps(stripped, ensure_ascii=False)) + tool_schema_bytes
    return max(1, chars * 2) + image_count * IMAGE_TOKENS_PER_FRAME


def normalized_usage(usage):
    """Fill a missing total only when both provider counters are present."""
    if not isinstance(usage, dict):
        return usage
    result = dict(usage)
    prompt, completion = result.get('prompt_tokens'), result.get('completion_tokens')
    if (type(prompt) is int and type(completion) is int
            and type(result.get('total_tokens')) is not int):
        result['total_tokens'] = prompt + completion
    return result


class ModelFailure(Exception):
    def __init__(self, kind, retry_after=0):
        self.kind = kind
        self.retry_after = retry_after


# No proxy inheritance (credentials must not traverse an unexpected local proxy), no redirects.
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


class DeepSeek:
    def __init__(self, c, budget=None, audit=None):
        self.c = c
        self.key = os.environ.get(c['model']['key_env'], '')
        self.http = opener()
        # Unified budget lifecycle; no ledger client means no managed reservation.
        self.budget = budget
        self.audit = audit
        # Optional per-turn sampling set by the caller after a model snapshot.
        self.sampling = {}
        # Vendor/model capability record, resolved once per client snapshot.
        base = c['model'].get('base_url', '')
        name = c['model'].get('name', '')
        self.provider = (provider_profiles.provider_for_base(base)
                         or str(c['model'].get('provider') or 'custom'))
        self.capabilities = provider_profiles.capabilities(self.provider, name)
        if isinstance(c['model'].get('stream_usage'), bool):
            self.capabilities['stream_usage'] = c['model']['stream_usage']
        # Per-request measurement fields set by the controller.
        self.purpose = ''
        self.turn_id = ''
        self.request_id = ''
        self.attempt_no = 0
        self.retry_reason = ''
        self.tool_schema_bytes = 0
        self.image_bytes = 0
        self.image_digests = []
        # A reasoning model needs more wall time than a non-thinking one; use
        # whichever is larger so a smaller configured value cannot truncate it.
        self.timeout_seconds = max(float(c['model'].get('timeout_seconds') or 0),
                                   float(self.capabilities.get('timeout_seconds') or 0))

    def request_meta(self):
        return dict(provider=self.provider, model=self.c['model'].get('name', ''),
                    purpose=self.purpose or 'chat', turn_id=self.turn_id,
                    request_id=self.request_id or getattr(self, 'request_record_id', ''),
                    attempt=self.attempt_no, retry_reason=self.retry_reason,
                    tool_schema_bytes=self.tool_schema_bytes,
                    image_bytes=self.image_bytes,
                    image_digests=list(self.image_digests)[:8],
                    image_token_estimate=len(self.image_digests) * IMAGE_TOKENS_PER_FRAME,
                    image_estimate_basis='unknown_dimensions_per_image',
                    capability_source=self.capabilities.get('source', ''))

    def _sampling_fields(self):
        allowed = ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty')
        result = {}
        for key in allowed:
            value = (self.sampling or {}).get(key)
            if type(value) in (int, float) and math.isfinite(value):
                result[key] = float(value)
        return result

    def _json_mode(self):
        return bool((self.c['model'].get('response_format') or {}).get('type') == 'json_object')

    def _budget_begin(self, messages, max_tokens):
        guard = getattr(self, 'request_guard', None)
        reason = guard() if guard else ''
        if reason:
            raise ModelFailure('pre_request_blocked:' + reason)
        if self.budget is None:
            if str(self.c.get('mode') or '') == 'live':
                # Live mode must be metered; a directly constructed client without
                # the shared runtime is a legacy entry and is refused before sending.
                raise ModelFailure('budget_unavailable')
            return None
        estimated = estimate_model_input_tokens(messages, self.tool_schema_bytes) + max(0, int(max_tokens or 0))
        try:
            row = self.budget.budget_begin(
                estimated_tokens=estimated, call_id=uuid.uuid4().hex,
                task_id='', detail=dict(kind='controller_model',
                                        model=self.c['model']['name'],record_id=getattr(self,'request_record_id','')))
        except Exception as exc:
            # Only an explicit quota rejection means the budget is exhausted.
            # Runtime/ledger failures still fail closed, with a distinct cause.
            kind = ('budget_exceeded' if isinstance(exc, RuntimeBlocked)
                    and exc.code == 'budget_exceeded' else 'budget_unavailable')
            raise ModelFailure(kind) from None
        rid = row.get('id') if isinstance(row, dict) else None
        if not isinstance(rid, str) or not rid:
            raise ModelFailure('budget_unavailable')
        self.last_budget_reservation_id=rid
        return rid

    def _budget_start(self, rid):
        guard = getattr(self, 'request_guard', None)
        reason = guard() if guard else ''
        if reason:
            self._budget_release(rid, reason)
            raise ModelFailure('pre_request_blocked:' + reason)
        self.budget.budget_start(rid)
        hook=getattr(self,'request_started_hook',None)
        if hook:hook(rid)

    def _audit_error(self, event, **fields):
        audit = getattr(self, 'audit', None)
        if audit is not None:
            with contextlib.suppress(Exception):
                audit.write(event, **fields)

    def _budget_settle(self, rid, usage):
        try:
            self.budget.budget_settle(rid, usage if isinstance(usage, dict) else None)
            return True
        except Exception as exc:
            self._audit_error('budget_settle_failed', reservation_id=str(rid or ''), exception_type=type(exc).__name__)
            return False

    def _budget_unknown(self, rid):
        try:
            self.budget.budget_unknown(rid)
        except Exception as exc:
            self._audit_error('budget_unknown_failed', reservation_id=str(rid or ''), exception_type=type(exc).__name__)

    def _budget_release(self, rid, reason):
        try:
            self.budget.budget_release(rid, reason=reason)
        except Exception as exc:
            self._audit_error('budget_release_failed', reservation_id=str(rid or ''), reason=str(reason or ''), exception_type=type(exc).__name__)

    def generate(self, messages, max_output_tokens=None, reasoning_effort=None):
        c = self.c['model']
        limit = c['max_output_tokens'] if max_output_tokens is None else max_output_tokens
        reasoning_effort = reasoning_effort or getattr(self, 'reasoning_effort', '')
        connection = dict(provider=self.provider, model=c['name'],
                          capabilities=self.capabilities)
        body, decisions = model_client.build_body(
            connection, messages, max_tokens=limit, stream=True,
            json_mode=self._json_mode(), sampling=self._sampling_fields(),
            reasoning_effort=reasoning_effort, include_usage=True)
        req = urllib.request.Request(provider_profiles.chat_url(c['base_url']),
                                     data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                                     headers={**provider_profiles.auth_headers(self.provider, self.key), 'Content-Type': 'application/json'},
                                     method='POST')
        rid = self._budget_begin(messages, limit)
        self.last_reasoning_text = ''
        if rid:
            try:
                self._budget_start(rid)
            except ModelFailure:
                raise
            except Exception:
                self._budget_unknown(rid)
                raise ModelFailure('budget_start_failed') from None
        try:
            text, usage, metrics = self._generate(req, time.perf_counter(), decisions)
        except BaseException:
            if rid:
                # Timeout/HTTP/protocol failures after start are unknown, never retried.
                self._budget_unknown(rid)
            raise
        if rid and not self._budget_settle(rid, usage):
            # A lost settle is committed without a receipt; its estimate keeps counting.
            self._budget_unknown(rid)
        return text, usage, metrics

    def _generate(self, req, started_at, decisions=None):
        c = self.c['model']
        start = started_at
        chunks, usage, ttft, first_delta, done = [], None, None, None, False
        finish_reason = None
        size = 0
        deltas = 0
        reasoning_chars = 0
        reasoning_chunks = []
        reasoning_cap = 48000
        self.last_reasoning_text = ''
        payload_fields = set()
        status = 0
        watchdog = None
        try:
            with self.http.open(req, timeout=self.timeout_seconds) as resp:
                status = resp.status
                if resp.status != 200:
                    raise ModelFailure('http_status')
                stream_socket = getattr(getattr(getattr(resp, 'fp', None), 'raw', None), '_sock', None)
                def abort_stream():
                    if stream_socket:
                        try:
                            stream_socket.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                register = getattr(self, '_abort_register', None)
                if callable(register):
                    register(abort_stream)
                watchdog = threading.Timer(max(0.001, self.timeout_seconds - (time.perf_counter() - start)), abort_stream)
                watchdog.daemon = True
                watchdog.start()
                # readline with size bound; socket timeout plus absolute time checked even on keepalive.
                while True:
                    left = self.timeout_seconds - (time.perf_counter() - start)
                    if left <= 0:
                        raise ModelFailure('timeout')
                    # CPython HTTPResponse socket, best effort; also guarded externally by bounded stream size.
                    sock = getattr(getattr(getattr(resp, 'fp', None), 'raw', None), '_sock', None)
                    if sock:
                        sock.settimeout(left)
                    line = resp.readline(65537)
                    if not line:
                        break
                    size += len(line)
                    if size > 262144 or len(line) > 65536:
                        raise ModelFailure('response_too_large')
                    if not line.startswith(b'data:'):
                        continue
                    payload = line[5:].strip()
                    if payload == b'[DONE]':
                        done = True
                        watchdog.cancel()
                        break
                    data = json.loads(payload)
                    if isinstance(data, dict):
                        payload_fields.update(str(k) for k in data)
                    event = model_client.parse_stream_event(data)
                    if event.get('usage') is not None:
                        usage = event['usage']
                    if event.get('finish_reason') is not None:
                        finish_reason = event['finish_reason']
                    # Reasoning is a private thinking stream. It is counted for
                    # diagnostics but never appended to the visible reply.
                    if event.get('reasoning'):
                        chunk_r = str(event['reasoning'])
                        reasoning_chars += len(chunk_r)
                        if reasoning_cap > 0:
                            take = chunk_r[:reasoning_cap]
                            reasoning_chunks.append(take)
                            reasoning_cap -= len(take)
                    content = event.get('text')
                    if content:
                        elapsed = (time.perf_counter() - start) * 1000
                        first_delta = elapsed if first_delta is None else first_delta
                        ttft = elapsed if ttft is None else ttft
                        chunks.append(content)
                        deltas += 1
                if not done:
                    watchdog.cancel()
                    raise ModelFailure('stream_incomplete')
            text = ''.join(chunks)
            reasoning_text = ''.join(reasoning_chunks)
            self.last_reasoning_text = reasoning_text
            if not text.strip() and reasoning_chars:
                # A reasoning-only turn did not produce an answer. This is not a
                # provider-side blank reply and must not trigger a rewrite that
                # would claim the thought was the answer.
                raise ModelFailure('reasoning_only')
            usage_view = model_client.usage_fields(usage)
            return text, usage, {'model_ttft_ms': ttft, 'model_total_ms': (time.perf_counter() - start) * 1000,
                                 'finish_reason': finish_reason, 'http_status': status, 'stream': 'sse',
                                 'sse_done': bool(done), 'sse_deltas': deltas,
                                 'content_chars': len(text), 'visible_chars': len(text.strip()),
                                 'reasoning_chars': reasoning_chars,
                                 'reasoning_content': reasoning_text,
                                 'usage_state': usage_view['state'],
                                 'usage_coverage': usage_view['coverage'],
                                 'tool_choice_mode': (decisions or {}).get('tool_choice', ''),
                                 'reasoning_effort': (decisions or {}).get('reasoning_effort', ''),
                                 'dropped_fields': (decisions or {}).get('dropped', []),
                                 'payload_fields': sorted(payload_fields),
                                 'request_meta': self.request_meta(),
                                 'response_format': str((c.get('response_format') or {}).get('type') or 'off')}
        except urllib.error.HTTPError as e:
            retry = 0
            if e.code == 429:
                try:
                    retry = max(0, float(e.headers.get('Retry-After', '0')))
                except ValueError:
                    pass
            raise ModelFailure('429' if e.code == 429 else f'http_{e.code}', retry) from None
        except (TimeoutError, socket.timeout):
            raise ModelFailure('timeout') from None
        except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
            raise ModelFailure('transport_or_protocol') from None
        finally:
            if watchdog:
                watchdog.cancel()

    def complete(self, messages, tools=None, max_output_tokens=None, reasoning_effort=None):
        reasoning_effort = reasoning_effort or getattr(self, 'reasoning_effort', '')
        # Tool-aware calls use a bounded non-streaming response; plain chat keeps SSE.
        if tools:
            return self._complete_tools(messages, tools, max_output_tokens, reasoning_effort)
        text, usage, metrics = self.generate(messages, max_output_tokens, reasoning_effort)
        return text, usage, metrics, []

    def _complete_tools(self, messages, tools, max_output_tokens=None, reasoning_effort=None):
        c = self.c['model']
        limit = c['max_output_tokens'] if max_output_tokens is None else max_output_tokens
        forced = getattr(self, 'required_media_tool', None)
        # Named tool_choice objects are unsupported by some compatible gateways.
        # A single-tool list plus "required" is the portable forcing form; a
        # vendor whose capability record says auto-only receives "auto" and the
        # caller verifies that the required tool really ran.
        single = len(tools) == 1 and (tools[0].get('function') or {}).get('name') == forced
        choice = ('required' if single else {'type': 'function', 'function': {'name': forced}}) if forced else (
            'required' if getattr(self, 'require_media_lookup', False) else 'auto')
        # A JSON response format competes with tool calling on gateways whose
        # tool_choice is auto_only (for example GLM-5.3-Flash): when response_format
        # is json_object, the model emits JSON text instead of tool_calls even for
        # non-forced tools such as web_search/web_fetch. POLICY already requests JSON
        # on non-tool turns, and the reply parser accepts plain/fenced JSON.
        auto_only = (self.capabilities or {}).get('tool_choice', 'auto_only') == 'auto_only'
        force_tool = bool(forced or getattr(self, 'require_media_lookup', False))
        connection = dict(provider=self.provider, model=c['name'],
                          capabilities=self.capabilities)
        body, decisions = model_client.build_body(
            connection, messages, max_tokens=limit, stream=False, tools=tools,
            tool_choice=choice, forced_tool=forced if (forced and not single) else None,
            json_mode=self._json_mode() and not (tools and (force_tool or auto_only)),
            sampling=self._sampling_fields(),
            reasoning_effort=reasoning_effort, include_usage=False)
        req = urllib.request.Request(provider_profiles.chat_url(c['base_url']),
                                     data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                                     headers={**provider_profiles.auth_headers(self.provider, self.key), 'Content-Type': 'application/json'}, method='POST')
        rid = self._budget_begin(messages, limit)
        self.last_reasoning_text = ''
        if rid:
            try:
                self._budget_start(rid)
            except ModelFailure:
                raise
            except Exception:
                self._budget_unknown(rid)
                raise ModelFailure('budget_start_failed') from None
        start = time.perf_counter()
        watchdog = None
        timed_out = threading.Event()
        try:
            with self.http.open(req, timeout=self.timeout_seconds) as resp:
                if resp.status != 200:
                    raise ModelFailure('http_status')
                tool_sock = getattr(getattr(getattr(resp, 'fp', None), 'raw', None), '_sock', None)
                def abort_tools_http():
                    if tool_sock:
                        try:
                            tool_sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                register = getattr(self, '_abort_register', None)
                if callable(register) and tool_sock:
                    register(abort_tools_http)
                left = self.timeout_seconds - (time.perf_counter() - start)
                if left <= 0:
                    raise ModelFailure('timeout')
                if tool_sock:
                    tool_sock.settimeout(left)
                def on_timeout():
                    timed_out.set()
                    abort_tools_http()
                watchdog = threading.Timer(max(0.001, left), on_timeout)
                watchdog.daemon = True
                watchdog.start()
                raw = resp.read(262145)
                watchdog.cancel()
                if timed_out.is_set():
                    raise ModelFailure('timeout')
            if len(raw) > 262144:
                raise ModelFailure('response_too_large')
            data = json.loads(raw)
            parsed = model_client.parse_completion(data)
            usage = parsed['usage']
            elapsed = (time.perf_counter() - start) * 1000
            content = parsed['text']
            reasoning = parsed['reasoning']
            self.last_reasoning_text = str(reasoning or '')[:48000]
            if not parsed['tool_calls'] and not content.strip() and reasoning:
                raise ModelFailure('reasoning_only')
            usage_view = model_client.usage_fields(usage)
            # Lengths and field names only: assistant reasoning text and page
            # text are never copied into diagnostics.
            transport = {'http_status': resp.status, 'stream': 'json',
                         'content_chars': len(content), 'visible_chars': len(content.strip()),
                         'reasoning_chars': len(reasoning),
                         'message_fields': sorted(str(k) for k in parsed['message']),
                         'usage_state': usage_view['state'],
                         'usage_coverage': usage_view['coverage'],
                         'tool_choice_mode': decisions.get('tool_choice', ''),
                         'dropped_fields': decisions.get('dropped', []),
                         'request_meta': self.request_meta(),
                         'response_format': ('json_object' if decisions.get('json_mode') else 'off')}
        except urllib.error.HTTPError as e:
            if rid:
                self._budget_unknown(rid)
            retry = 0
            if e.code == 429:
                try:
                    retry = max(0, float(e.headers.get('Retry-After', '0')))
                except ValueError:
                    pass
            raise ModelFailure('429' if e.code == 429 else f'http_{e.code}', retry) from None
        except (TimeoutError, socket.timeout):
            if rid:
                self._budget_unknown(rid)
            raise ModelFailure('timeout') from None
        except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
            if rid:
                self._budget_unknown(rid)
            if timed_out.is_set():
                raise ModelFailure('timeout') from None
            raise ModelFailure('transport_or_protocol') from None
        except BaseException:
            if rid:
                self._budget_unknown(rid)
            raise
        finally:
            if watchdog:
                watchdog.cancel()
        if rid and not self._budget_settle(rid, usage):
            self._budget_unknown(rid)
        return (content, usage,
                {'model_ttft_ms': elapsed, 'model_total_ms': elapsed, 'streaming': False,
                 'finish_reason': parsed['finish_reason'],
                 # The complete assistant message is kept only inside the current
                 # tool transaction so reasoning can be echoed per protocol.
                 'assistant_message': parsed['message'],
                 'reasoning_content': reasoning,
                 **transport},
                parsed['tool_calls'])


class SearchClient:
    """Official DeepSeek Search/Fetch only. Read-only, bounded, never executes page text."""

    def __init__(self, c):
        self.c = c
        self.key = os.environ.get(c['model']['key_env'], '')
        self.http = opener()

    def _post(self, path, body):
        s = self.c['search']
        req = urllib.request.Request(local_url(s['base_url'], True) + path,
                                     data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                                     headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'}, method='POST')
        with self.http.open(req, timeout=s['timeout_seconds']) as resp:
            if resp.status != 200:
                raise RuntimeError('http_status')
            raw = resp.read(s['max_response_bytes'] + 1)
        if len(raw) > s['max_response_bytes']:
            raise RuntimeError('response_too_large')
        return json.loads(raw)

    def search(self, query):
        s = self.c['search']
        try:
            data = self._post(s['tools_path'], {'query': query, 'count': s['count'], 'need_content': bool(s['need_content'])})
            items = []
            for row in (data.get('results') or [])[:s['count']]:
                if not isinstance(row, dict):
                    continue
                url = str(row.get('url') or '')
                if not research.public_url(url):
                    continue
                items.append({
                    'title': str(row.get('title') or '')[:200],
                    'url': url,
                    'summary': str(row.get('summary') or row.get('snippet') or '')[:s['max_summary_chars']],
                    'date':str(row.get('published_at') or row.get('date') or '')[:60],
                })
            return {'ok': bool(items), 'results': items, 'error': '' if items else 'no_results'}
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError, KeyError, TypeError, RuntimeError) as ex:
            timeout=isinstance(ex,(TimeoutError,socket.timeout)) or isinstance(getattr(ex,'reason',None),(TimeoutError,socket.timeout))
            return {'ok': False, 'results': [], 'error': ('http_'+str(ex.code) if isinstance(ex,urllib.error.HTTPError) else ('timeout' if timeout else 'search_failed'))}

    def fetch(self, url):
        s = self.c['search']
        try:
            data = self._post(s['fetch_path'], {'url': url})
            content = str(data.get('content') or '')[:s['max_content_chars']]
            return {'ok': bool(content), 'title': str(data.get('title') or '')[:200], 'content': content, 'error': '' if content else 'empty'}
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError, KeyError, TypeError, RuntimeError):
            return {'ok': False, 'title': '', 'content': '', 'error': 'fetch_failed'}


class SearchBlocked(RuntimeError):
    """Readiness gate refused a search/fetch before any provider request."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = str(reason or 'managed_search_blocked')


class ManagedSearchClient:
    """Read-only search/fetch behind the unified runtime gate and budget.

    The provider is only reached when the controller runtime reports no block
    for this conversation and the search/tool switches, and a central budget
    slot has been reserved. Tool quota and USD stay in the controller store;
    this wrapper adds the shared runtime state check and a call-marker
    reservation in the central ledger. The ledger counts tokens, while search
    provider pricing is per request, so the reservation is a reservation marker
    (one token) rather than a fabricated provider receipt; a successful call is
    committed at the estimate with ``usage_unknown``, never with fake tokens.
    """

    CATEGORIES = ('web_search', 'external_tools')
    BUDGET_TOKENS = 1

    def __init__(self, client, runtime, categories=CATEGORIES):
        self.client, self.runtime = client, runtime
        self.categories = tuple(categories)

    def blocked_reason(self, conversation=None):
        if self.runtime is None:
            return 'managed_search_required'
        try:
            check = getattr(self.runtime, 'control_check', None)
            if callable(check):
                return check(conversation=conversation, categories=self.categories) or ''
            return self.runtime.ready_reason() or ''
        except Exception:
            return 'runtime_unavailable'

    def _require_ready(self, conversation=None):
        reason = self.blocked_reason(conversation)
        if reason:
            raise SearchBlocked(reason)

    def _budget_begin(self, kind, detail):
        runtime = self.runtime
        if not hasattr(runtime, 'budget_begin'):
            return None
        body = dict(detail, kind='controller_' + kind, tool=kind, accounting='call_marker')
        try:
            row = runtime.budget_begin(estimated_tokens=self.BUDGET_TOKENS,
                                       call_id=uuid.uuid4().hex, detail=body)
        except RuntimeBlocked as exc:
            raise SearchBlocked(exc.code or 'budget_unavailable') from None
        except Exception:
            raise SearchBlocked('budget_unavailable') from None
        rid = row.get('id') if isinstance(row, dict) else None
        if not isinstance(rid, str) or not rid:
            raise SearchBlocked('budget_unavailable')
        try:
            runtime.budget_start(rid)
        except Exception:
            self._budget_unknown(rid)
            raise SearchBlocked('budget_unavailable') from None
        return rid

    def _budget_unknown(self, rid):
        try:
            self.runtime.budget_unknown(rid)
        except Exception:
            pass

    def _budget_end(self, rid, ok):
        if not rid:
            return
        try:
            if ok:
                self.runtime.budget_settle(rid, {'tool_calls': 1})
            else:
                self.runtime.budget_unknown(rid)
        except Exception:
            self._budget_unknown(rid)

    def search(self, query, conversation=None):
        self._require_ready(conversation)
        rid = self._budget_begin('search', {'query_chars': len(query)})
        try:
            result = self.client.search(query)
        except BaseException:
            self._budget_end(rid, False)
            raise
        self._budget_end(rid, isinstance(result, dict) and result.get('ok') is True)
        return result

    def fetch(self, url, conversation=None):
        self._require_ready(conversation)
        rid = self._budget_begin('fetch', {'url_chars': len(url)})
        try:
            result = self.client.fetch(url)
        except BaseException:
            self._budget_end(rid, False)
            raise
        self._budget_end(rid, isinstance(result, dict) and result.get('ok') is True)
        return result
