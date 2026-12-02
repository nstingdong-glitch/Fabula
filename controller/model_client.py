"""OpenAI-compatible payload building and response parsing.

This module is transport-free. It filters request fields by the resolved
vendor/model capability record, parses reasoning separately from visible text,
and reports usage coverage without inventing zeros. Reasoning tokens are never
added on top of completion tokens: providers that expose both already include
reasoning in the completion count.
"""
import json
import math

THINKING_FIELDS = ('thinking', 'reasoning_effort')
SAMPLING_FIELDS = ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def build_body(connection, messages, *, max_tokens, stream, tools=None,
               tool_choice='auto', forced_tool=None, json_mode=False,
               sampling=None, reasoning_effort=None, include_usage=True):
    """Build a provider body and a machine-readable field decision record."""
    caps = connection.get('capabilities') or {}
    model_name = str(connection['model'])
    if connection.get('provider') == 'vertex' and model_name and '/' not in model_name:
        model_name = 'google/' + model_name
    body = dict(model=model_name, messages=messages,
                max_tokens=int(max_tokens), stream=bool(stream))
    meta = dict(dropped=[], applied=[], tool_choice=tool_choice,
                reasoning_effort='', json_mode=False)
    thinking = caps.get('thinking', 'none')
    if thinking == 'forced':
        # GLM-5.3 / GLM-5.3-Flash reason by default. thinking.type=disabled is
        # rejected by the vendor, so the level is the only control.
        if caps.get('reasoning_effort'):
            level = str(reasoning_effort or caps.get('default_reasoning_effort') or 'low')
            levels = tuple(caps.get('reasoning_levels') or ())
            if levels and level not in levels:
                level = caps.get('default_reasoning_effort') or levels[0]
            body['reasoning_effort'] = level
            meta['reasoning_effort'] = level
            meta['applied'].append('reasoning_effort')
        else:
            meta['dropped'].append('reasoning_effort')
    elif thinking == 'disable':
        body['thinking'] = {'type': 'disabled'}
        meta['applied'].append('thinking.disabled')
    elif thinking == 'toggle':
        enabled = bool(reasoning_effort)
        body['thinking'] = {'type': 'enabled' if enabled else 'disabled'}
        meta['applied'].append('thinking.' + ('enabled' if enabled else 'disabled'))
        if enabled and caps.get('reasoning_effort'):
            level = str(caps.get('default_reasoning_effort') or '' if reasoning_effort is True else reasoning_effort).strip().lower()
            levels = tuple(caps.get('reasoning_levels') or ())
            if (not levels or level in levels) and level not in ('true', 'false', ''):
                body['reasoning_effort'] = level
                meta['reasoning_effort'] = level
                meta['applied'].append('reasoning_effort')
    elif reasoning_effort and caps.get('reasoning_effort'):
        level = str(caps.get('default_reasoning_effort') or '' if reasoning_effort is True else reasoning_effort).strip().lower()
        levels = tuple(caps.get('reasoning_levels') or ())
        if levels and level not in levels:
            level = str(caps.get('default_reasoning_effort') or '').strip().lower()
        if level and level not in ('true', 'false'):
            body['reasoning_effort'] = level
            meta['reasoning_effort'] = level
            meta['applied'].append('reasoning_effort')
        else:
            meta['dropped'].append('reasoning_effort')
    # Sampling is sent only when the exact vendor/model record accepts it.
    allowed = tuple(caps.get('sampling') or ())
    if isinstance(sampling, dict):
        for key in SAMPLING_FIELDS:
            value = sampling.get(key)
            if key in allowed and _number(value):
                body[key] = float(value)
                meta['applied'].append(key)
            elif value is not None:
                meta['dropped'].append(key)
    if json_mode:
        if caps.get('json_mode'):
            body['response_format'] = {'type': 'json_object'}
            meta['json_mode'] = True
        else:
            meta['dropped'].append('response_format')
    if tools:
        if caps.get('tools', True):
            body['tools'] = tools
            body['tool_choice'] = choice_value(caps, tool_choice, forced_tool)
            meta['tool_choice'] = body['tool_choice']
            if body['tool_choice'] == 'auto' and (forced_tool or tool_choice != 'auto'):
                # The caller must verify that the required tool really ran.
                meta['tool_choice_downgraded'] = True
        else:
            meta['dropped'].append('tools')
    if stream and include_usage and caps.get('stream_usage', True):
        body['stream_options'] = {'include_usage': True}
        meta['applied'].append('stream_options')
    elif stream and include_usage:
        meta['dropped'].append('stream_options')
    cap = caps.get('max_output_tokens')
    if isinstance(cap, int) and cap > 0 and body['max_tokens'] > cap:
        body['max_tokens'] = cap
        meta['max_tokens_clamped'] = cap
    return body, meta


def _named_choice(name):
    return {'type': 'function', 'function': {'name': str(name)}}


def choice_value(caps, tool_choice='auto', forced_tool=None):
    mode = caps.get('tool_choice', 'auto_only')
    if forced_tool:
        return _named_choice(forced_tool) if mode == 'full' else 'auto'
    if tool_choice == 'required':
        return 'required' if mode == 'full' else 'auto'
    if isinstance(tool_choice, dict):
        return tool_choice if mode == 'full' else 'auto'
    return 'auto'


def message_of(body):
    choices = body.get('choices') if isinstance(body, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get('message') if isinstance(choice.get('message'), dict) else {}
    return choice, message


def parse_completion(body):
    """Return text/reasoning/tool calls/finish/usage from a non-stream body."""
    choice, message = message_of(body)
    choices = body.get('choices') if isinstance(body, dict) else None
    protocol_valid = (isinstance(choices, list) and bool(choices)
                      and isinstance(choices[0], dict)
                      and isinstance(choices[0].get('message'), dict))
    content = message.get('content')
    reasoning = message.get('reasoning_content')
    if not isinstance(reasoning, str):
        reasoning = message.get('reasoning') if isinstance(message.get('reasoning'), str) else ''
    return dict(
        text=content if isinstance(content, str) else '',
        reasoning=reasoning or '',
        tool_calls=message.get('tool_calls') if isinstance(message.get('tool_calls'), list) else [],
        finish_reason=choice.get('finish_reason'),
        usage=body.get('usage') if isinstance(body.get('usage'), dict) else None,
        message=message,
        protocol_valid=protocol_valid,
        provider_model=body.get('model') if isinstance(body, dict) else None,
    )


def parse_stream_event(data):
    """Parse one SSE JSON object without assuming DeepSeek-only fields.

    A provider may send a usage-only frame with no choices, a reasoning delta,
    a content delta, or tool-call deltas. None of these is an error.
    """
    result = dict(text='', reasoning='', tool_calls=[], usage=None, finish_reason=None)
    if not isinstance(data, dict):
        return result
    usage = data.get('usage')
    if isinstance(usage, dict):
        result['usage'] = usage
    for choice in data.get('choices') or []:
        if not isinstance(choice, dict):
            continue
        if choice.get('finish_reason') is not None:
            result['finish_reason'] = choice['finish_reason']
        delta = choice.get('delta')
        if not isinstance(delta, dict):
            continue
        content = delta.get('content')
        if isinstance(content, str) and content:
            result['text'] = content
        reasoning = delta.get('reasoning_content')
        if not isinstance(reasoning, str):
            reasoning = delta.get('reasoning')
        if isinstance(reasoning, str) and reasoning:
            result['reasoning'] = reasoning
        calls = delta.get('tool_calls')
        if isinstance(calls, list):
            result['tool_calls'] = calls
    return result


TOKEN_FIELDS = ('prompt_tokens', 'completion_tokens', 'total_tokens',
                'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')


def usage_fields(usage):
    """Standardise provider usage while preserving unknown fields.

    ``reasoning_tokens`` is reported for display only. It is not added to the
    total because compliant providers already include it in completion_tokens.
    """
    result = dict(tokens={}, cached_tokens=None, reasoning_tokens=None,
                  cache_miss_tokens=None, coverage={}, state='unknown')
    if not isinstance(usage, dict):
        return result
    tokens = {key: usage[key] for key in TOKEN_FIELDS
              if type(usage.get(key)) is int and usage[key] >= 0}
    prompt_details = usage.get('prompt_tokens_details')
    if isinstance(prompt_details, dict) and type(prompt_details.get('cached_tokens')) is int:
        tokens.setdefault('prompt_cache_hit_tokens', prompt_details['cached_tokens'])
    completion_details = usage.get('completion_tokens_details')
    if isinstance(completion_details, dict) and type(completion_details.get('reasoning_tokens')) is int:
        result['reasoning_tokens'] = completion_details['reasoning_tokens']
    if 'prompt_tokens' not in tokens and type(usage.get('input_tokens')) is int:
        tokens['prompt_tokens'] = usage['input_tokens']
    if 'completion_tokens' not in tokens and type(usage.get('output_tokens')) is int:
        tokens['completion_tokens'] = usage['output_tokens']
    if 'total_tokens' not in tokens and all(key in tokens for key in ('prompt_tokens', 'completion_tokens')):
        tokens['total_tokens'] = tokens['prompt_tokens'] + tokens['completion_tokens']
    result['tokens'] = tokens
    result['cached_tokens'] = tokens.get('prompt_cache_hit_tokens')
    if 'prompt_tokens' in tokens and 'prompt_cache_hit_tokens' in tokens:
        result['cache_miss_tokens'] = max(0, tokens['prompt_tokens'] - tokens['prompt_cache_hit_tokens'])
    result['coverage'] = {key: key in tokens for key in TOKEN_FIELDS}
    result['coverage']['reasoning_tokens'] = result['reasoning_tokens'] is not None
    result['state'] = 'known' if 'total_tokens' in tokens or all(
        key in tokens for key in ('prompt_tokens', 'completion_tokens')) else 'unknown'
    return result


def response_shape(value):
    """Small diagnostic shape without copying user or reasoning text."""
    if not isinstance(value, str):
        return 'missing'
    stripped = value.strip()
    if not stripped:
        return 'empty'
    if stripped.startswith('{') or stripped.startswith('['):
        return 'json'
    if stripped.startswith('```'):
        return 'fenced'
    return 'text'
