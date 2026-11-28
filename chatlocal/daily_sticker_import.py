"""Explicit, source-scoped import of files placed in the local sticker folder."""
import hashlib
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

from .mcp_chat_media import MAX_BYTES, pixels

EXTENSIONS={'.png','.jpg','.jpeg','.gif','.webp'}
# Originals imported by the library live in a content-addressed folder; the
# folder watcher must never re-import its own copies.
NAMESPACE_DIR=re.compile(r'^[a-f0-9]{32}$')


def folder(access):
    base=Path(access.path).parent.resolve()
    root=base/'mcp-chat-library'
    if root.exists() and root.resolve()!=root:
        raise ValueError('本地表情目录已被重定向，请检查目录位置。')
    return root


def _walk_files(root):
    for current,dirs,names in os.walk(root):
        dirs[:]=sorted(
            (d for d in dirs if not d.startswith('.') and not NAMESPACE_DIR.fullmatch(d)
             and not (Path(current)/d).is_symlink()),
            key=str.casefold)
        for name in sorted(names,key=str.casefold):
            path=Path(current)/name
            if path.suffix.lower() not in EXTENSIONS or path.is_symlink() or not path.is_file():
                continue
            yield path


def file_at(access,name):
    if (not isinstance(name,str) or not name or len(name)>500 or '\\' in name
            or any(ord(c)<32 for c in name)):
        raise ValueError('文件名无效。')
    parts=Path(name).parts
    if not parts or any(part in ('','.','..') or ':' in part for part in parts):
        raise ValueError('文件名无效。')
    root=folder(access);path=root.joinpath(*parts);current=root
    for part in parts:
        current=current/part
        if current.is_symlink():
            raise ValueError('文件不可用或格式不支持，请刷新目录。')
    if (path.suffix.lower() not in EXTENSIONS or not path.is_file()
            or path.resolve()!=path):
        raise ValueError('文件不可用或格式不支持，请刷新目录。')
    if path.stat().st_size>MAX_BYTES:raise ValueError('图片超过单张 6 MiB 上限。')
    return path


def scan(access):
    root=folder(access)
    if not root.exists():return dict(directory=str(root),files=[],truncated=False)
    items=[]
    for path in _walk_files(root):
        if len(items)>=200:return dict(directory=str(root),files=items,truncated=True)
        stat=path.stat();relative=path.relative_to(root)
        items.append(dict(name=relative.as_posix(),bytes=stat.st_size,mtime=stat.st_mtime,
                          folder=(relative.parent.as_posix() if relative.parent!=Path('.') else '')))
    return dict(directory=str(root),files=items,truncated=False)


def read_file(access,name):
    raw=file_at(access,name).read_bytes()
    info,_=pixels(raw)
    return raw,info


def import_one(controller,group,name):
    if not controller or not controller.capabilities:raise ValueError('请先连接并开始群聊，再导入到已授权的群。')
    if not isinstance(group,str) or group not in controller.c.get('reply_groups',[]):
        raise ValueError('请选择当前允许回复的群。')
    adapter=controller.capabilities
    if not adapter.owned:raise ValueError('当前群聊来源不可导入。')
    event=SimpleNamespace(group=group,user=controller.c['admin']['admin_qq'],personality_id=controller.personality_id)
    grant=adapter.grant(event);row=adapter.row(event,grant)
    raw,info=read_file(adapter.media.access,name)
    sha=hashlib.sha256(raw).hexdigest();library=adapter.media.library
    old=library.find(grant,row,sha)
    if old and old['local_bytes']:
        existing,state=library.verified_bytes(grant,row,old)
        if existing is None:
            if state not in ('local_missing','hash_changed','local_unavailable'):
                raise ValueError('已入库原件不可用，请检查本地图库。')
            restored=library.pin(grant,row,old,raw)
            if restored['state']!='SAVED':
                raise ValueError(restored.get('note') or '已入库原件不可用，请检查本地图库。')
            return dict(state='restored',sha256=sha,filename=name,format=info['format'])
        old_info=json.loads(old['info'])
        aliases=old_info.get('manual_filenames',[])
        if not isinstance(aliases,list):aliases=[]
        if name not in aliases and len(aliases)<20:
            old_info['manual_filename']=old_info.get('manual_filename') or name
            old_info['manual_filenames']=aliases+[name]
            folder=Path(name).parent.as_posix()
            if folder!='.':old_info['folder']=folder
            gid, account = library.identity(grant, row)
            with library.access.connect() as db:
                db.execute('UPDATE sticker_library SET info=?,updated=? WHERE grant_id=? AND account=? AND digest=?',
                           (json.dumps(old_info,ensure_ascii=False),time.time(),gid,account,sha))
        return dict(state='duplicate',sha256=sha,filename=name)
    info['manual_filename']=name
    info['manual_filenames']=[name]
    folder=Path(name).parent.as_posix()
    if folder!='.':info['folder']=folder
    if not old and not library.remember(grant,row,dict(ref='{}',origin='manual-file'),raw,info):
        raise ValueError('当前群表情条目已达上限。')
    if old:
        with library.access.connect() as db:
            old_info=json.loads(old['info']);old_info['manual_filename']=name;old_info['manual_filenames']=[name]
            if folder!='.':old_info['folder']=folder
            gid, account = library.identity(grant, row)
            db.execute('UPDATE sticker_library SET info=?,updated=? WHERE grant_id=? AND account=? AND digest=?',
                       (json.dumps(old_info,ensure_ascii=False),time.time(),gid,account,sha))
    item=library.find(grant,row,sha)
    if controller.personality_id != event.personality_id or group not in controller.c.get('reply_groups',[]):
        raise ValueError('群授权或人格已改变，请重新选择。')
    adapter.grant(event,grant['id'])  # Authorization must still match after file validation.
    result=library.pin(grant,row,item,raw)
    if result['state']!='SAVED':raise ValueError(result.get('note') or '本地表情导入失败。')
    return dict(state='imported',sha256=sha,filename=name,format=info['format'])


def scan_page(library, *, offset=0, limit=200, recursive=False):
    """Paginated local sticker folder scanner without the 200-file truncation cliff."""
    import os
    from pathlib import Path
    base = Path(library.root)
    offset = max(0, int(offset))
    limit = max(1, min(500, int(limit)))
    if not base.is_dir():
        return dict(root=str(base), items=[], total=0, offset=offset, limit=limit, has_more=False, next_offset=offset)
    collected = []
    if recursive:
        for cur, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith('.') and not NAMESPACE_DIR.fullmatch(d) and not (Path(cur) / d).is_symlink()
            )
            for name in sorted(names):
                p = Path(cur) / name
                if not p.is_symlink() and p.suffix.lower() in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}:
                    collected.append(p)
    else:
        for p in sorted(base.iterdir()):
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}:
                collected.append(p)
    total = len(collected)
    page = collected[offset:offset + limit]
    items = []
    for p in page:
        try:
            st = p.stat()
            items.append(dict(
                filename=str(p.relative_to(base)),
                bytes=int(st.st_size),
                modified=float(st.st_mtime),
            ))
        except OSError:
            continue
    next_off = offset + len(page)
    return dict(
        root=str(base),
        items=items,
        total=total,
        offset=offset,
        limit=limit,
        has_more=next_off < total,
        next_offset=next_off,
    )
