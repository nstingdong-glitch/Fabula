"""Describe imported local stickers with the native vision model.

The folder name is only a category hint, never image knowledge. A sticker is
marked ready only after the model has actually seen its pixels and returned a
description; failures leave the row unchanged for a later retry.
"""
import json
import sqlite3
from types import SimpleNamespace

from .config import settings, vision_capability
from .mcp_sticker_library import SHARED_ACCOUNT, SHARED_GRANT_ID
from .vision import VisionProvider, frames_for

QUESTION = ('请描述这张聊天表情包：画面里有什么、图中的文字、角色的表情或动作、'
            '适合表达的情绪和使用场景。看不清的地方直接说看不清，不要猜。')


def _rows(access):
    with access.connect() as db:
        rows = [dict(r) for r in db.execute(
            'SELECT * FROM sticker_library WHERE grant_id=? AND account=? '
            'AND local_bytes>0 AND ready=0 ORDER BY updated DESC,digest',
            (SHARED_GRANT_ID, SHARED_ACCOUNT))]
    # The batch is for folder-organized imports (the new sets). Older unready
    # root files stay untouched unless they are explicitly selected later.
    return [
        row for row in rows
        if (json.loads(row['info'] or '{}').get('folder')
            or json.loads(row['info'] or '{}').get('manual_filename')
            or row.get('origin') in ('manual-file', 'pack_import', 'auto_steal'))
    ]


def pending(access):
    return _rows(access)


def _provider():
    values = settings()
    capability = vision_capability(values)
    if not capability.get('effective'):
        raise ValueError('当前模型未声明视觉能力，请先在模型设置中开启看图。')
    if not values.get('API_KEY'):
        raise ValueError('请先配置模型 API Key。')
    config = dict(values, VISION_PROVIDER='deepseek',
                  VISION_API_BASE=values['API_BASE'],
                  VISION_API_KEY=values['API_KEY'],
                  VISION_MODEL=values['MODEL'])
    return VisionProvider(config)


def _category(info):
    folder = str(info.get('folder') or '').strip('/')
    if not folder:
        return ''
    name = folder.split('/')[-1]
    return name.split('_', 1)[-1][:24]


def describe_one(controller, row, provider=None):
    if not controller or not getattr(controller, 'capabilities', None):
        raise ValueError('请先连接并开始群聊，再识图。')
    groups = controller.c.get('reply_groups') or []
    if not groups:
        raise ValueError('还没有允许回复的群。')
    adapter = controller.capabilities
    if not getattr(adapter, 'owned', False):
        raise ValueError('当前群聊来源不可识图。')
    event = SimpleNamespace(group=groups[0], user=controller.c['admin']['admin_qq'],
                            personality_id=controller.personality_id)
    grant = adapter.grant(event)
    context_row = adapter.row(event, grant)
    library = adapter.media.library
    item = library.find(grant, context_row, row['digest'])
    if item is None:
        raise ValueError('本地原件记录不存在。')
    info = json.loads(item['info'] or '{}')
    path = library.path(item['grant_id'], item['account'], item['digest'],
                        image_format=info.get('format'))
    if not path.is_file():
        raise ValueError('本地原件缺失，请重新导入。')
    frames, _total = frames_for(path, edge=1024)
    if not frames:
        raise ValueError('图片无法解码。')
    result = (provider or _provider())._cloud(frames, question=QUESTION, context=())
    if result.get('error'):
        raise ValueError(str(result['error']))
    ocr = str(result.get('ocr') or '').strip()
    visual = str(result.get('description') or '').strip()
    # Put the visible text first: it is the strongest selection hint and must
    # survive the catalog's bounded description.
    description = ((ocr + '。') if ocr else '') + visual
    if not description:
        raise ValueError('视觉模型没有返回描述。')
    category = _category(info)
    tags = [category] if category else []
    if ocr and len(ocr) <= 12 and ocr not in tags:
        tags.append(ocr)
    library.note(grant, context_row, {'digest': row['digest']},
                 dict(description=description[:200],
                      tags=tags,
                      emotion='', usage='', avoid='', uncertainty=''))
    return dict(state='described', filename=info.get('manual_filename', ''),
                description=description[:200])


def run(app, *, limit=1):
    controller = getattr(getattr(app.state, 'tulpa_controller', None), 'controller', None)
    access = app.state.tulpa_mcp.access
    rows = _rows(access)
    processed, failed = [], []
    provider = None
    for row in rows[:max(1, min(3, int(limit)))]:
        info = json.loads(row['info'] or '{}')
        name = info.get('manual_filename', '')
        try:
            if provider is None:
                provider = _provider()
            processed.append(describe_one(controller, row, provider))
        except (ValueError, OSError, sqlite3.Error) as exc:
            failed.append(name + '：' + str(exc)[:120])
    return dict(processed=processed, failed=failed,
                pending=len(_rows(access)))
