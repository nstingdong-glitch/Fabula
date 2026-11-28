"""Per-request usage snapshots. Repeated streaming totals replace, never add.

The legacy numeric usage dictionary stays consumable by existing views. Field
coverage is additive metadata, allowing the admin view to preserve unknowns.
"""
TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens',
              'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens',
              'reasoning_tokens')


def clean_usage(value):
    if not isinstance(value, dict):
        return {}
    result = {k: v for k, v in value.items() if k in TOKEN_KEYS and type(v) is int and v >= 0}
    details = value.get('prompt_tokens_details')
    if 'prompt_cache_hit_tokens' not in result and isinstance(details, dict):
        cached = details.get('cached_tokens')
        if type(cached) is int and cached >= 0:
            result['prompt_cache_hit_tokens'] = cached
    completion = value.get('completion_tokens_details')
    if 'reasoning_tokens' not in result and isinstance(completion, dict):
        reasoning = completion.get('reasoning_tokens')
        if type(reasoning) is int and reasoning >= 0:
            # Display-only: compliant providers already include reasoning in
            # completion_tokens, so it must never be added to the total again.
            result['reasoning_tokens'] = reasoning
    if 'total_tokens' not in result and all(k in result for k in TOKEN_KEYS[:2]):
        result['total_tokens'] = result['prompt_tokens'] + result['completion_tokens']
    return result


class RequestUsage:
    def __init__(self):
        self.snapshots = {}
        self.meta = {}

    def update(self, request, usage, meta=None):
        fields = clean_usage(usage)
        if isinstance(meta, dict):
            # Request-level measurement, never credentials or raw prompts.
            allowed = ('purpose', 'provider', 'model', 'attempt', 'retry_reason',
                       'turn_id', 'request_id', 'stage', 'finish_reason', 'elapsed_ms',
                       'tool_count', 'image_count', 'media_digests', 'blocks',
                       'sent', 'reserved_only', 'receipt')
            self.meta.setdefault(request, {}).update(
                {key: meta[key] for key in allowed if key in meta})
        if fields:
            current = self.snapshots.setdefault(request, {})
            current.update(fields)
            # A newer partial snapshot can make a previously derived total stale.
            if 'total_tokens' not in usage and all(k in current for k in TOKEN_KEYS[:2]):
                current['total_tokens'] = current['prompt_tokens'] + current['completion_tokens']

    def record(self, request):
        """One request view: usage, field coverage and lifecycle metadata."""
        usage = dict(self.snapshots.get(request) or {})
        meta = dict(self.meta.get(request) or {})
        return dict(request=request, usage=usage, meta=meta,
                    coverage={key: key in usage for key in TOKEN_KEYS},
                    usage_state=('known' if 'total_tokens' in usage
                                 or all(key in usage for key in TOKEN_KEYS[:2])
                                 else 'unknown'),
                    sent=bool(meta.get('sent', 'sent' in meta)),
                    receipt=bool(meta.get('receipt', 'total_tokens' in usage)))

    def totals(self):
        return {key: sum(item[key] for item in self.snapshots.values() if key in item)
                for key in TOKEN_KEYS if any(key in item for item in self.snapshots.values())}

    def coverage(self):
        return {key: sum(key in item for item in self.snapshots.values()) for key in TOKEN_KEYS}
