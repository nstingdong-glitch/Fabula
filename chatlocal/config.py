import json
import os
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_POINTER = ROOT / 'data-location.json'


def _data_location():
    """Resolve the user's chosen data folder without silently creating a new one.

    The pointer is written only after a verified migration. If the chosen disk
    is unavailable, the previous folder keeps the installation usable; if no
    recorded folder is readable, startup fails explicitly instead of creating an
    empty database that would look like lost history.
    """
    default = ROOT / 'data'
    if not DATA_POINTER.exists():
        return default, ''
    try:
        value = json.loads(DATA_POINTER.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'数据位置记录无法读取：{exc}。原数据未被删除，请修复 {DATA_POINTER.name}。') from None
    if not isinstance(value, dict):
        raise RuntimeError(f'数据位置记录格式无效：{DATA_POINTER}。未创建空数据库。')
    names = (('current', '当前位置'), ('previous', '原位置'))
    for key, label in names:
        raw = str(value.get(key) or '').strip()
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            path = ROOT / path
        try:
            path = path.resolve()
            populated = any((path / name).exists() for name in
                            ('chats.sqlite3', 'mcp-access.sqlite3', 'controller'))
            if path.is_dir() and populated:
                return path, ('' if key == 'current' else
                              f'当前位置不可用，已继续使用原位置：{path}')
        except OSError:
            continue
    raise RuntimeError(
        f'记录的数据位置均不可用（{value.get("current") or value.get("previous") or "未记录"}）；'
        f'未创建空数据库。请恢复磁盘，或修正 {DATA_POINTER}。')


DATA, DATA_WARNING = _data_location()
DB = DATA / 'chats.sqlite3'
for folder in (DATA, ROOT / '.tmp', ROOT / '.cache', ROOT / 'imports'):
    folder.mkdir(exist_ok=True)
os.environ['GRADIO_ANALYTICS_ENABLED'] = 'False'
os.environ['GRADIO_TEMP_DIR'] = str(ROOT / '.tmp' / 'gradio')
os.environ['HF_HOME'] = str(ROOT / '.cache' / 'huggingface')
os.environ['TEMP'] = str(ROOT / '.tmp')
os.environ['TMP'] = str(ROOT / '.tmp')


# Bounds catch typos without silently changing the requested budget.
AGENT_LIMITS = {
    'AGENT_MAX_REQUESTS': (12, 2, 40),
    'AGENT_MAX_TOOL_CALLS': (30, 1, 100),
    'AGENT_MAX_MESSAGES': (300, 1, 1000),
    'AGENT_MAX_EVIDENCE_CHARS': (72000, 1000, 240000),
    'AGENT_MAX_REQUEST_CHARS': (200000, 16000, 600000),
    'AGENT_MAX_SECONDS': (600, 30, 1800),
    'AGENT_MAX_OUTPUT_TOKENS': (16384, 1024, 65536),
    'AGENT_STREAM_IDLE_SECONDS': (90, 20, 300),
}


def settings():
    from dotenv import dotenv_values
    values = dotenv_values(ROOT / '.env')
    return {key: os.environ.get(key, values.get(key) or default).strip()
            for key, default in [('API_BASE', 'https://api.deepseek.com'),
                                   ('API_KEY', ''), ('MODEL', 'deepseek-flash'),
                                   ('PROVIDER', ''), ('API_KEY_HOST', ''),
                                   ('LEARNING_API_BASE', ''), ('LEARNING_MODEL', ''),
                                   ('LEARNING_API_KEY', ''), ('LEARNING_API_KEY_HOST', ''),
                                   ('SEARCH_BASE', ''), ('SEARCH_API_KEY',''), ('AUTO_COLLECT_STICKERS','false'), ('MODEL_VISION', 'false'),
                                 ('MODEL_VISION_MODELS', ''), ('MODEL_VISION_VERIFIED', ''),
                                 ('OBSERVATION_TOPIC_GROUP', ''),
                                 ('AGENT_REASONING_EFFORT', 'high'),
                                 *((k,str(v[0])) for k,v in AGENT_LIMITS.items())]}


def _model_list(value):
    items = value if isinstance(value, (list, tuple)) else str(value or '').replace(';', ',').split(',')
    result = []
    for item in items:
        name = str(item).strip()
        if name and name not in result:
            result.append(name)
    return result


def vision_capability(values=None):
    """Declared vision support, kept separate from a real image test.

    A model name is never assumed to read images. Operators must declare the
    model in MODEL_VISION_MODELS and may separately record models that passed a
    real image request in MODEL_VISION_VERIFIED.
    """
    current = values if isinstance(values, dict) else settings()
    model = str(current.get('MODEL') or '').strip()
    enabled = str(current.get('MODEL_VISION') or '').strip().lower() == 'true'
    declared = _model_list(current.get('MODEL_VISION_MODELS'))
    verified = _model_list(current.get('MODEL_VISION_VERIFIED'))
    declared_ok = bool(model) and model in declared
    effective = bool(enabled and declared_ok)
    if effective:
        reason = ''
    elif not enabled:
        reason = 'vision_disabled'
    else:
        reason = 'vision_model_not_declared'
    return dict(model=model, enabled=enabled, declared=declared, verified=verified,
                declared_ok=declared_ok, effective=effective,
                verified_for_model=bool(effective and model in verified),
                reason=reason,
                note='声明支持图片输入不等于已实测；只有真实图片请求成功后才应把模型列入 MODEL_VISION_VERIFIED。')


def agent_options(config):
    result={}
    for key,(default,low,high) in AGENT_LIMITS.items():
        value=config.get(key,default)
        try:
            if isinstance(value,bool): raise ValueError()
            parsed=int(str(value))
            if not low<=parsed<=high: raise ValueError()
        except (ValueError,TypeError):
            raise ValueError(f'{key} 必须是 {low}–{high} 之间的整数。') from None
        result[key.removeprefix('AGENT_').lower()]=parsed
    effort=str(config.get('AGENT_REASONING_EFFORT','high')).strip().lower()
    if effort not in ('none','low','high','max'):
        raise ValueError('AGENT_REASONING_EFFORT 必须为 none、low、high 或 max。')
    result['reasoning_effort']=effort
    if result['max_request_chars']<result['max_evidence_chars']+16000:
        raise ValueError('AGENT_MAX_REQUEST_CHARS 至少比 AGENT_MAX_EVIDENCE_CHARS 多 16000，给工具说明及历史留出空间。')
    return result


def local_path(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    if not (path.is_relative_to(ROOT) or path.is_relative_to(DATA)):
        raise ValueError('仅允许程序目录或已确认的数据目录内的文件；导入文件请放入程序目录下的 imports 文件夹。')
    return path


def stored_path(path):
    """Path as saved in the database: relative to the program folder, else to the data folder.

    Rows written while the data folder lived inside the program folder stay
    readable unchanged. A data folder on another disk is recorded relative to
    itself, so the reference still resolves after that folder is moved again.
    """
    path = Path(path).resolve()
    for base in (ROOT, DATA):
        if path.is_relative_to(base):
            return path.relative_to(base).as_posix()
    return str(path)


def data_path(value):
    """Resolve a path saved by ``stored_path``, or by an older program-folder-relative row."""
    text = str(value or '')
    path = Path(text).expanduser()
    if not path.is_absolute() and text.strip():
        try:
            current = (DATA / path).resolve()
            exists = current.exists()
        except OSError:
            exists = False
        if exists:
            return local_path(current)
    return local_path(path)


def write_bytes_atomic(path, data):
    """Publish a content-addressed file in one step; a crash never leaves a partial file."""
    path = Path(path)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.part')
    try:
        with temp.open('wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except OSError:
        # A concurrent writer published identical content first and a reader
        # holds it open on Windows: the file is already in place.
        if not path.exists() or path.stat().st_size != len(data):
            raise
    finally:
        temp.unlink(missing_ok=True)
