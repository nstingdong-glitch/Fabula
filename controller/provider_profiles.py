"""Vendor presets, connection resolution and per-model capability data.

The controller and the Tulpa product share this module. It owns data only:
which vendor a base URL belongs to, which model family a model ID names, and
which OpenAI-compatible request fields that exact vendor/model pair accepts.
No credential is logged, and a key saved for one host is never offered to a
different host without the user re-entering it.

Capabilities are keyed by vendor profile plus an explicit model family table.
A model name is never guessed from a loose substring such as "glm" or "flash";
an unknown model receives conservative defaults and is flagged as unverified.
"""
from urllib.parse import urlparse

# Standard pay-as-you-go roots only. Coding-plan or gateway-only endpoints are
# deliberately not used as general chat endpoints.
PRESETS = (
    dict(id='deepseek', name='DeepSeek 官方',
         base_url='https://api.deepseek.com',
         docs='https://api-docs.deepseek.com/',
         models=['deepseek-flash', 'deepseek-chat', 'deepseek-reasoner']),
    dict(id='zhipu', name='智谱 GLM（国内）',
         base_url='https://open.bigmodel.cn/api/paas/v4',
         docs='https://docs.bigmodel.cn/cn/guide/develop/openai/introduction',
         models=['glm-5.3-flash', 'glm-5.3', 'glm-4.7-flash']),
    dict(id='zai', name='Z.ai（国际）',
         base_url='https://api.z.ai/api/paas/v4',
         docs='https://docs.z.ai/guides/develop/openai/python',
         models=['glm-5.3-flash', 'glm-5.3', 'glm-4.7-flash']),
    dict(id='openrouter', name='OpenRouter',
         base_url='https://openrouter.ai/api/v1',
         docs='https://openrouter.ai/docs',
         models=['z-ai/glm-5.3', 'deepseek/deepseek-chat']),
    dict(id='siliconflow', name='硅基流动 SiliconFlow',
         base_url='https://api.siliconflow.cn/v1',
         docs='https://docs.siliconflow.cn/',
         models=['deepseek-ai/DeepSeek-V3', 'zai-org/GLM-4.6']),
    dict(id='dashscope', name='阿里云百炼 DashScope',
         base_url='https://dashscope.aliyuncs.com/compatible-mode/v1',
         docs='https://help.aliyun.com/zh/model-studio/',
         models=['qwen-plus', 'qwen-max']),
    dict(id='moonshot', name='Moonshot Kimi',
         base_url='https://api.moonshot.cn/v1',
         docs='https://platform.moonshot.cn/docs/',
         models=['kimi-k2-0905-preview', 'moonshot-v1-8k']),
    dict(id='custom', name='OpenAI 兼容自定义地址',
         base_url='', docs='', models=[]),
)

HOST_PROFILES = (
    ('api.deepseek.com', 'deepseek'),
    ('open.bigmodel.cn', 'zhipu'),
    ('api.z.ai', 'zai'),
    ('openrouter.ai', 'openrouter'),
    ('api.siliconflow.cn', 'siliconflow'),
    ('dashscope.aliyuncs.com', 'dashscope'),
    ('api.moonshot.cn', 'moonshot'),
)

# Explicit per-model capability records. ``thinking`` values:
#   disable  - the model accepts thinking.type=disabled (and thinking is off by default)
#   toggle   - thinking can be enabled or disabled explicitly
#   forced   - reasoning is always on; never send thinking.type=disabled
#   none     - no thinking field is accepted
# ``tool_choice`` values: full (auto/required/named), auto_only (auto only).
MODEL_CAPABILITIES = {
    ('deepseek', 'deepseek-flash'): dict(
        thinking='disable', reasoning_effort=False, tool_choice='full',
        json_mode=True, stream_usage=True, vision=False,
        sampling=('temperature', 'top_p'), timeout_seconds=30),
    ('deepseek', 'deepseek-chat'): dict(
        thinking='disable', reasoning_effort=False, tool_choice='full',
        json_mode=True, stream_usage=True, vision=False,
        sampling=('temperature', 'top_p'), timeout_seconds=30),
    ('deepseek', 'deepseek-reasoner'): dict(
        thinking='forced', reasoning_effort=False, tool_choice='auto_only',
        json_mode=False, stream_usage=True, vision=False,
        sampling=(), timeout_seconds=60, note='推理模型不发送采样参数与 thinking=disabled。'),
    ('zhipu', 'glm-5.3'): dict(
        thinking='forced', reasoning_effort=True, reasoning_levels=('low', 'high', 'max'),
        default_reasoning_effort='low', tool_choice='auto_only', json_mode=True,
        stream_usage=True, vision=False, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=8192),
    ('zhipu', 'glm-5.3-flash'): dict(
        thinking='forced', reasoning_effort=True, reasoning_levels=('low', 'high', 'max'),
        default_reasoning_effort='low', tool_choice='auto_only', json_mode=True,
        stream_usage=True, vision=True, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=8192),
    ('zhipu', 'glm-4.7-flash'): dict(
        thinking='toggle', reasoning_effort=False, tool_choice='auto_only',
        json_mode=True, stream_usage=True, vision=False, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=4096),
    ('zai', 'glm-5.3'): dict(
        thinking='forced', reasoning_effort=True, reasoning_levels=('low', 'high', 'max'),
        default_reasoning_effort='low', tool_choice='auto_only', json_mode=True,
        stream_usage=True, vision=False, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=8192),
    ('zai', 'glm-5.3-flash'): dict(
        thinking='forced', reasoning_effort=True, reasoning_levels=('low', 'high', 'max'),
        default_reasoning_effort='low', tool_choice='auto_only', json_mode=True,
        stream_usage=True, vision=True, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=8192),
    ('zai', 'glm-4.7-flash'): dict(
        thinking='toggle', reasoning_effort=False, tool_choice='auto_only',
        json_mode=True, stream_usage=True, vision=False, sampling=('temperature',),
        timeout_seconds=60, max_output_tokens=4096),
}

VENDOR_DEFAULTS = {
    'deepseek': dict(thinking='disable', reasoning_effort=False, tool_choice='full',
                     json_mode=True, stream_usage=True, vision=False,
                     sampling=('temperature', 'top_p'), timeout_seconds=30,
                     context_tokens=64000),
    # The current Zhipu-compatible API documents tool_choice=auto only, and
    # recommends adjusting temperature or top_p rather than both.
    # Unknown Zhipu models may force thinking or reject the field entirely;
    # send no thinking control until the exact model is listed above.
    'zhipu': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                  json_mode=True, stream_usage=True, vision=False,
                  sampling=('temperature',), timeout_seconds=60, context_tokens=128000),
    'zai': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                json_mode=True, stream_usage=True, vision=False,
                sampling=('temperature',), timeout_seconds=60, context_tokens=128000),
    'openrouter': dict(thinking='none', reasoning_effort=False, tool_choice='full',
                       json_mode=True, stream_usage=True, vision=False,
                       sampling=('temperature', 'top_p'), timeout_seconds=60, context_tokens=128000),
    'siliconflow': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                        json_mode=True, stream_usage=True, vision=False,
                        sampling=('temperature', 'top_p'), timeout_seconds=60, context_tokens=128000),
    'dashscope': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                      json_mode=True, stream_usage=True, vision=False,
                      sampling=('temperature', 'top_p'), timeout_seconds=60, context_tokens=128000),
    'moonshot': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                     json_mode=True, stream_usage=True, vision=False,
                     sampling=('temperature', 'top_p'), timeout_seconds=60, context_tokens=128000),
    'custom': dict(thinking='none', reasoning_effort=False, tool_choice='auto_only',
                   json_mode=False, stream_usage=False, vision=False,
                   sampling=('temperature', 'top_p'), timeout_seconds=60, context_tokens=64000),
}

PURPOSE_PREFIX = {'chat': '', 'learning': 'LEARNING_'}


class ConnectionError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def preset(profile_id):
    return next((dict(item) for item in PRESETS if item['id'] == profile_id), None)


def presets():
    """Public preset data for the settings UI; no secrets are included."""
    return [dict(id=item['id'], name=item['name'], base_url=item['base_url'],
                 docs=item['docs'], models=list(item['models'])) for item in PRESETS]


def provider_for_base(base):
    try:
        host = (urlparse(str(base or '')).hostname or '').lower()
    except ValueError:
        return ''
    for suffix, profile in HOST_PROFILES:
        if host == suffix or host.endswith('.' + suffix):
            return profile
    return ''


def normalize_base(value):
    """Validate a model API root without changing its path.

    The Zhipu root already ends in ``/api/paas/v4``; only ``/chat/completions``
    is appended later. Nothing here adds ``/v1``.
    """
    raw = str(value or '').strip().rstrip('/')
    parsed = urlparse(raw)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConnectionError('address', 'API 地址必须是完整根地址，且不能包含账号、查询参数或片段。')
    if (parsed.scheme != 'https'
            and not (parsed.scheme == 'http'
                     and parsed.hostname in ('127.0.0.1', 'localhost', '::1'))):
        raise ConnectionError('address', '云端 API 地址必须使用 HTTPS；本机服务允许 HTTP。')
    return raw


def chat_url(base):
    root = normalize_base(base)
    if root.endswith('/chat/completions'):
        return root
    return root + '/chat/completions'


def model_key(model):
    return str(model or '').strip().lower()


def capabilities(profile, model):
    """Capabilities for one vendor+model pair, never a name-substring guess."""
    profile = profile or provider_for_base('')
    exact = MODEL_CAPABILITIES.get((profile, model_key(model)))
    if exact is not None:
        result = dict(exact)
        result.update(profile=profile, model=str(model or ''), source='exact')
        result.setdefault('reasoning_levels', ())
        result.setdefault('default_reasoning_effort', '')
        result.setdefault('max_output_tokens', None)
        result.setdefault('context_tokens',
                          (VENDOR_DEFAULTS.get(profile) or {}).get('context_tokens', 64000))
        result.setdefault('note', '')
        return result
    base = dict(VENDOR_DEFAULTS.get(profile) or VENDOR_DEFAULTS['custom'])
    base.update(profile=profile, model=str(model or ''), source='vendor_default',
                reasoning_levels=(), default_reasoning_effort='',
                max_output_tokens=None,
                note='未收录该型号的逐项能力，按厂商保守默认处理；工具与 JSON 仍由本地校验。')
    return base


def resolve(values, purpose='chat', *, require_key=True):
    """Resolve the connection for one purpose from environment-style keys.

    ``values`` is a settings mapping (API_BASE/MODEL/API_KEY/API_KEY_HOST/
    PROVIDER). Chat inherits the base keys; learning may override them with
    ``LEARNING_*`` but defaults to the same connection. Vision keeps its own
    existing keys and is not silently redirected here.
    """
    values = values if isinstance(values, dict) else {}
    prefix = PURPOSE_PREFIX.get(purpose, '')
    base = str(values.get(prefix + 'API_BASE') or '').strip()
    model = str(values.get(prefix + 'MODEL') or '').strip()
    key = str(values.get(prefix + 'API_KEY') or '').strip()
    if prefix and not base:
        base = str(values.get('API_BASE') or '').strip()
    if prefix and not model:
        model = str(values.get('MODEL') or '').strip()
    if prefix and not key:
        key = str(values.get('API_KEY') or '').strip()
    if not base and not model:
        raise ConnectionError('not_configured', '尚未配置模型地址与模型名称。')
    if not model:
        raise ConnectionError('not_configured', '尚未填写模型名称。')
    if not base:
        raise ConnectionError('not_configured', '尚未填写 API 地址。')
    if require_key and not key:
        raise ConnectionError('not_configured', '尚未配置 API Key。')
    root = normalize_base(base)
    profile = provider_for_base(root) or str(values.get('PROVIDER') or '').strip()
    if profile not in {item['id'] for item in PRESETS}:
        profile = 'custom'
    saved_host = str(values.get(prefix + 'API_KEY_HOST')
                     or values.get('API_KEY_HOST') or '').strip().lower()
    if (prefix and values.get(prefix + 'API_KEY')
            and not values.get(prefix + 'API_KEY_HOST')):
        # A purpose-specific key without its own host record is not evidence
        # that it belongs to the chat host; do not block the learning purpose.
        saved_host = ''
    host = (urlparse(root).hostname or '').lower()
    if saved_host and host and saved_host != host and str(values.get('PROVIDER') or '') != 'custom':
        raise ConnectionError(
            'key_host_mismatch',
            '当前 API Key 是为 %s 保存的，不能自动发送到 %s；请重新填写新服务的 Key。'
            % (saved_host, host))
    return dict(ok=True, provider=profile, preset=preset(profile),
                base_url=root, model=model, key=key, key_host=saved_host or host,
                capabilities=capabilities(profile, model))


def profile_status(values):
    """Read-only view of the current connection for the settings UI."""
    try:
        connection = resolve(values, require_key=False)
    except ConnectionError as exc:
        return dict(ok=False, code=exc.code, message=str(exc),
                    presets=presets())
    caps = connection['capabilities']
    return dict(ok=True, provider=connection['provider'],
                provider_name=(connection['preset'] or {}).get('name', connection['provider']),
                base_url=connection['base_url'], model=connection['model'],
                has_key=bool(connection['key']),
                capabilities={key: caps[key] for key in (
                    'text', 'vision', 'tools', 'tool_choice', 'json_mode',
                    'stream_usage', 'thinking', 'reasoning_effort',
                    'sampling', 'timeout_seconds', 'source') if key in caps},
                note=caps.get('note', ''), presets=presets())
