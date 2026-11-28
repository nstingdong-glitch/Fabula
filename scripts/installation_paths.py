"""Resolve the user-state paths declared by the controller configuration.

The offline migration and the program upgrader must cover the *actual* state
directory (for example ``var/controller``), not only a fixed legacy default.
Both scripts share this resolver so the coverage list cannot drift apart.
Only the standard library is used and no configured value is secret.
"""
import json
from pathlib import Path

CONFIG_CANDIDATES = ('config.json', 'src/controller/config.json',
                     'config.example.json', 'src/controller/config.example.json')
USER_KEYS = ('state_directory', 'persona_path', 'memory_path', 'stickers.index_path')
NATIVE_PERSONA_DIR = 'chatlocal/prompts/mcp_chat'
_MISSING = object()


def native_persona_path(name):
    """The existing Tulpa catalog is user-editable, including bundled cards."""
    parts = Path(name).as_posix().replace('\\', '/').casefold()
    return parts == NATIVE_PERSONA_DIR or parts.startswith(NATIVE_PERSONA_DIR + '/')


class PathError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _relative(root, value):
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = Path(root) / candidate
    try:
        return candidate.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        raise PathError('path_outside_root', '配置的用户资产超出安装目录：' + str(value)) from None


def _read(value, key):
    """Read ``key`` from the config, where ``stickers.index_path`` is nested."""
    current = value
    for part in key.split('.'):
        if not isinstance(current, dict):
            raise PathError('config_invalid', '配置路径的父项必须是对象：' + key)
        if part not in current:
            return _MISSING
        current = current[part]
    return current


def declared(root, mapping=None):
    """Return {key: (relative POSIX path, origin)} for each declared user path.

    ``mapping`` is an explicit {key: path} map (paths relative to the install
    root). Otherwise the effective controller config is read and relative
    values resolve from the config directory, exactly like controller.load_config.
    """
    root = Path(root).resolve()
    if mapping is not None:
        if not isinstance(mapping, dict):
            raise PathError('asset_map_invalid', '显式资产映射必须是对象。')
        unknown = set(mapping) - set(USER_KEYS)
        if unknown:
            raise PathError('asset_map_invalid',
                            '显式资产映射包含未知键：' + ','.join(sorted(unknown)))
        for key, value in mapping.items():
            if not isinstance(value, str) or not value.strip():
                raise PathError('asset_map_invalid', '显式资产路径必须是非空字符串：' + key)
        return {key: (_relative(root, value), 'explicit-map')
                for key, value in mapping.items()}
    for name in CONFIG_CANDIDATES:
        path = root / name
        if not path.is_file():
            continue
        try:
            value = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError):
            raise PathError('config_invalid', '控制器配置损坏，未继续：' + name) from None
        if not isinstance(value, dict):
            raise PathError('config_invalid', '控制器配置损坏，未继续：' + name)
        found = {}
        for key in USER_KEYS:
            raw = _read(value, key)
            if raw is _MISSING:
                continue
            if not isinstance(raw, str) or not raw.strip():
                raise PathError('config_invalid', '配置的用户资产路径必须是非空字符串：' + key)
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = path.parent / candidate
            found[key] = (_relative(root, candidate), 'config:' + name)
        return found
    return {}
