"""UI preferences (including onboarding dismissal) and a flat asset manifest.

The file is still ``data/ui-preferences.json``; the old ``show_reasoning`` key
stays and unknown keys are rejected.  Saving UI choices never touches persona,
model, memory or session bindings.  The manifest lists only image files that
live directly in the allowed web directory: no path separators, no symlinks,
no traversal, no arbitrary read endpoint.
"""
import json
import os
import tempfile
import threading
from pathlib import Path

from .config import DATA, ROOT

DEFAULTS = dict(
    show_reasoning=True, onboarding_dismissed=False, theme='warm-claude', character='claude',
    framing=dict(mode='half', interaction_enabled=True,
                 free=dict(x=0, y=0, scale=1.0, hidden=False, locked=True)))
BINDINGS = {'warm-claude': 'claude', 'gpt-glass': 'gpt', 'deepseek-life': 'deepseek'}
REVERSE_BINDINGS = {character: theme for theme, character in BINDINGS.items()}
THEMES = tuple(BINDINGS)
CHARACTERS = tuple(BINDINGS.values())
THEME_LABELS = {'warm-claude': 'Claude 暖橙', 'gpt-glass': 'GPT 玻璃主题',
                'deepseek-life': 'DeepSeek 生活主题'}
CHARACTER_LABELS = {'claude': 'Claude · 橙白学者', 'gpt': 'GPT 娘 · 白龙礼服',
                    'deepseek': 'DeepSeek 娘 · 鲸尾女仆'}
MODES = ('half', 'full', 'free')
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.svg')
MANIFEST_LIMIT = 100
_LOCK = threading.RLock()


def _preferences_path(root=None, path=None):
    if path is not None:
        return Path(path)
    if root is None or Path(root).resolve() == ROOT.resolve():
        return DATA / 'ui-preferences.json'
    return Path(root) / 'data' / 'ui-preferences.json'


def _asset_root(root=None):
    return Path(root or ROOT) / 'web'


def _clean_text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError(f'{field} 必须是 1—64 字的文本。')
    if any(c in value for c in '/\\<>'):
        raise ValueError(f'{field} 含有不允许的字符。')
    return value.strip()


def _framing(value):
    if not isinstance(value, dict) or set(value) - {'mode', 'free', 'interaction_enabled'}:
        raise ValueError('framing 字段无效。')
    mode = value.get('mode', 'half')
    if mode not in MODES:
        raise ValueError('framing.mode 只能是 half、full 或 free。')
    enabled = value.get('interaction_enabled', True)
    if type(enabled) is not bool:
        raise ValueError('framing.interaction_enabled 必须是布尔值。')
    free = value.get('free', DEFAULTS['framing']['free'])
    if not isinstance(free, dict) or set(free) - {'x', 'y', 'scale', 'hidden', 'locked'}:
        raise ValueError('framing.free 字段无效。')
    result = dict(x=0, y=0, scale=1.0, hidden=False, locked=True)
    for key in ('x', 'y', 'scale'):
        number = free.get(key, result[key])
        if type(number) not in (int, float) or not -4000 <= number <= 4000:
            raise ValueError(f'framing.free.{key} 必须是有限数值。')
        result[key] = float(number)
    if 'scale' in free and not 0.2 <= result['scale'] <= 6:
        raise ValueError('framing.free.scale 必须在 0.2—6 之间。')
    hidden = free.get('hidden', False)
    if type(hidden) is not bool:
        raise ValueError('framing.free.hidden 必须是布尔值。')
    result['hidden'] = hidden
    locked = free.get('locked', True)
    if type(locked) is not bool:
        raise ValueError('framing.free.locked 必须是布尔值。')
    result['locked'] = locked
    return dict(mode=mode, interaction_enabled=enabled, free=result)


def read(root=None, *, path=None):
    pref_path = _preferences_path(root, path)
    defaults = json.loads(json.dumps(DEFAULTS))
    try:
        raw = json.loads(pref_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return dict(defaults, source='error',
                    note='偏好文件缺失或损坏，已使用默认值；未覆盖原文件。')
    if not isinstance(raw, dict):
        return dict(defaults, source='error', note='偏好文件不是 JSON 对象；未覆盖原文件。')
    result = defaults
    result['show_reasoning'] = raw['show_reasoning'] if isinstance(raw.get('show_reasoning'), bool) else True
    result['onboarding_dismissed'] = raw.get('onboarding_dismissed') is True
    if raw.get('theme') in THEMES:
        result['theme'] = raw['theme']
        result['character'] = BINDINGS[raw['theme']]
    elif raw.get('character') in CHARACTERS:
        result['character'] = raw['character']
        result['theme'] = REVERSE_BINDINGS[raw['character']]
    if isinstance(raw.get('framing'), dict):
        try:
            result['framing'] = _framing(raw['framing'])
        except ValueError:
            pass
    result['source'] = 'file'
    result['note'] = '旧 show_reasoning 键保留；主题与角色已绑定，未知或无效值回落默认，不改写文件。'
    return result


def save_theme_character(body, root=None, *, path=None):
    if not isinstance(body, dict) or set(body) - {'show_reasoning', 'onboarding_dismissed', 'theme', 'character', 'framing'}:
        raise ValueError('偏好字段无效。')
    with _LOCK:
        current = read(root, path=path)
        value = json.loads(json.dumps(DEFAULTS))
        value['show_reasoning'] = current['show_reasoning']
        value['onboarding_dismissed'] = current['onboarding_dismissed']
        value['theme'], value['character'] = current['theme'], current['character']
        value['framing'] = current['framing']
        if 'show_reasoning' in body:
            if type(body['show_reasoning']) is not bool:
                raise ValueError('show_reasoning 必须是布尔值。')
            value['show_reasoning'] = body['show_reasoning']
        if 'onboarding_dismissed' in body:
            if type(body['onboarding_dismissed']) is not bool:
                raise ValueError('onboarding_dismissed 必须是布尔值。')
            value['onboarding_dismissed'] = body['onboarding_dismissed']
        theme = character = None
        if 'theme' in body:
            theme = _clean_text(body['theme'], 'theme')
            if theme not in THEMES:
                raise ValueError('未知主题。')
        if 'character' in body:
            character = _clean_text(body['character'], 'character')
            if character not in CHARACTERS:
                raise ValueError('未知角色。')
        if theme is not None and character is not None and BINDINGS[theme] != character:
            raise ValueError('主题与角色已绑定，不能分别保存。')
        if theme is not None:
            value['theme'] = theme
            value['character'] = BINDINGS[theme]
        elif character is not None:
            value['character'] = character
            value['theme'] = REVERSE_BINDINGS[character]
        if 'framing' in body:
            merged = dict(value['framing'])
            merged.update(body['framing'] if isinstance(body['framing'], dict) else {})
            value['framing'] = _framing(merged)
        pref_path = _preferences_path(root, path)
        pref_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='ui-prefs-', suffix='.json',
                                         dir=pref_path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8'))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temp, pref_path)
        finally:
            temp.unlink(missing_ok=True)
    return dict(value, source='save',
                note='只保存界面偏好；未修改人格、模型配置、记忆、授权或会话绑定。')


def _character_choice(key, names):
    if key == 'claude':
        available = 'claude-halfbody.png' in names
        reason = '' if available else '缺少半身立绘 claude-halfbody.png'
    elif key == 'gpt':
        available = 'gpt-portrait-default.png' in names
        reason = '' if available else '缺少默认静态立绘 gpt-portrait-default.png'
    else:
        available = 'deepseek_portrait_default.png' in names
        reason = '' if available else '缺少默认静态立绘 deepseek_portrait_default.png'
    return available, reason


def _theme_character_choices(items):
    """Describe real availability; every theme is bound to exactly one character."""
    names = [item['name'] for item in items]
    themes = []
    for key in THEMES:
        if key == 'gpt-glass':
            theme_available = 'gpt-background.png' in names
            theme_reason = '' if theme_available else '缺少纯背景 gpt-background.png'
        elif key == 'deepseek-life':
            required = ('deepseek_background.png', 'deepseek_desk_foreground_masked.png')
            missing = [name for name in required if name not in names]
            theme_available = not missing
            theme_reason = '' if theme_available else '缺少生活主题素材 ' + '、'.join(missing)
        else:
            theme_available, theme_reason = True, ''
        character = BINDINGS[key]
        character_available, character_reason = _character_choice(character, names)
        available = theme_available and character_available
        reason = '；'.join(part for part in (theme_reason, character_reason) if part)
        themes.append(dict(id=key, label=THEME_LABELS[key], character=character,
                           available=available, reason=reason))
    characters = []
    for key in CHARACTERS:
        available, reason = _character_choice(key, names)
        characters.append(dict(id=key, label=CHARACTER_LABELS[key],
                               available=available, reason=reason))
    return themes, characters


def manifest(root=None, *, limit=MANIFEST_LIMIT):
    base = _asset_root(root)
    items = []
    try:
        entries = sorted(base.iterdir(), key=lambda path: path.name.casefold())
    except OSError:
        themes, characters = _theme_character_choices(items)
        return dict(items=[], count=0, themes=themes, characters=characters,
                    limits=dict(directories=1, suffixes=list(IMAGE_SUFFIXES)),
                    note='资源目录不存在；只允许直接放在 web 目录中的扁平图片。')
    for path in entries:
        if len(items) >= limit:
            break
        name = path.name
        if (not name or name.startswith('.') or path.is_symlink() or not path.is_file()
                or path.suffix.lower() not in IMAGE_SUFFIXES
                or '/' in name or '\\' in name):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        items.append(dict(name=name, bytes=size, type=path.suffix.lower().lstrip('.')))
    themes, characters = _theme_character_choices(items)
    return dict(items=items, count=len(items), themes=themes, characters=characters,
                limits=dict(directories=1, suffixes=list(IMAGE_SUFFIXES)),
                note='只列 web 目录下扁平的图片；选项由真实素材决定，缺失的禁用并注明原因。')
