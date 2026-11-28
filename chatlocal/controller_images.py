"""Bounded source-qualified image projection onto the existing ChatMedia cache."""
import base64,json,re,time
from types import SimpleNamespace
MAX_IMAGES=30
MAX_AGE=3600
MAX_FORWARD_IMAGES = 3

def initialize(media):
    with media.access.connect() as db:db.executescript('''
    CREATE TABLE IF NOT EXISTS controller_image_sources(
      session_id TEXT NOT NULL,conversation_id TEXT NOT NULL,message_id TEXT NOT NULL,
      sender TEXT NOT NULL,position INTEGER NOT NULL,asset_id TEXT NOT NULL,
      at REAL NOT NULL,valid INTEGER NOT NULL DEFAULT 1,memory_message_id INTEGER,
      PRIMARY KEY(session_id,message_id,position));
    CREATE INDEX IF NOT EXISTS controller_image_scope ON controller_image_sources(session_id,valid,at);
    ''')
    with media.access.connect() as db:
        if 'memory_message_id' not in {r['name'] for r in db.execute('PRAGMA table_info(controller_image_sources)')}:
            db.execute('ALTER TABLE controller_image_sources ADD COLUMN memory_message_id INTEGER')

def observe(adapter,e):
    refs=getattr(e,'image_refs',[])
    if not refs:return
    grant=adapter.grant(e);row=adapter.row(e,grant)
    if not grant['scope'].get('chat_images'):return
    initialize(adapter.media)
    now=adapter.ctrl.clock()
    with adapter.media.access.connect() as db:
        db.execute('DELETE FROM controller_image_sources WHERE at<?',(now-86400,))
    for position,ref in enumerate(refs[:MAX_IMAGES]):
        aid=adapter.media.upsert(row['id'],'context:'+e.mid+':'+str(position),ref)
        with adapter.media.access.connect() as db:
            db.execute('INSERT OR IGNORE INTO controller_image_sources(session_id,conversation_id,message_id,sender,position,asset_id,at,valid) VALUES(?,?,?,?,?,?,?,1)',
                # A remote clock can run ahead of ours; anchor future timestamps
                # to observation time without extending the lifetime of old images.
                (row['id'],row['conversation_id'],e.mid,e.user,position,aid,min(e.at,now)))

def invalidate(adapter,group,mid):
    from .mcp_access import _runtime_sequence
    with _runtime_sequence():_invalidate(adapter,group,mid)

def _invalidate(adapter,group,mid):
    initialize(adapter.media)
    cid=adapter.ctrl.c['bot_qq']+(':direct:'+group.split(':',1)[1] if group.startswith('private:') else ':group:'+group)
    with adapter.media.access.connect() as db:
        aids=[r[0] for r in db.execute('SELECT asset_id FROM controller_image_sources WHERE conversation_id=? AND message_id=?',(cid,str(mid)))]
        db.execute('UPDATE controller_image_sources SET valid=0 WHERE conversation_id=? AND message_id=?',(cid,str(mid)))
        for aid in aids:db.execute('DELETE FROM chat_media_assets WHERE id=?',(aid,))


def _read_forward_image(adapter, grant, row, ref):
    from .controller_capabilities import prepare_context_frames
    from .mcp_chat_media import pixels

    cancel = adapter.ctrl.stopping
    adapter.guard(grant, row['id'], 'read_chat_image', cancel)
    asset = dict(origin='forward:', digest='', ref=json.dumps(ref))
    result, pictures = pixels(adapter.media.bytes(row, asset, cancel, download_timeout=3))
    adapter.guard(grant, row['id'], 'read_chat_image', cancel)
    return prepare_context_frames(result, pictures)


def context(adapter,e):
    grant=adapter.grant(e);row=adapter.row(e,grant);initialize(adapter.media)
    if not (grant.get('scope') or {}).get('chat_images'):
        return [],dict(status='permission_disabled',items=[],
                       video=dict(status='permission_disabled',items=[]))
    vision_attr=getattr(adapter,'vision',False)
    vision=vision_attr() if callable(vision_attr) else vision_attr
    from .controller_video import observe_video
    try:
        video_status=observe_video(adapter,e,row,grant,vision)
    except Exception as exc:
        from .media_errors import diagnostic
        video_status=dict(status='unavailable',items=[],diagnostic=diagnostic(exc,'video'))
    e.video_status=video_status
    refs=list(getattr(e,'reply_ids',()))[:2]
    # Resolve only genuine native references, and check the returned source
    # before retaining anything; model-supplied message ids are never accepted.
    for mid in refs:
        with adapter.media.access.connect() as db:
            exists=db.execute("SELECT 1 FROM controller_image_sources s JOIN chat_media_assets a ON a.id=s.asset_id "
                              "WHERE s.session_id=? AND s.message_id=? AND a.origin NOT LIKE 'video-frame:%' LIMIT 1",
                              (row['id'],mid)).fetchone()
        if exists:continue
        try:
            cache=getattr(e,'quoted_raw_cache',None)
            if cache is None:
                e.quoted_raw_cache=cache={}
            raw=cache.get(str(mid))
            if raw is None:
                raw=adapter.media.client(row).call('get_msg',dict(message_id=mid))
                cache[str(mid)]=raw
            if e.group.startswith('private:'):
                if raw.get('message_type')!='private' or str(raw.get('user_id'))!=e.user:continue
            elif str(raw.get('group_id'))!=e.group:continue
            from .mcp_chat_media import image_ref
            images=[image_ref(x.get('data') or {}) for x in raw.get('message',[]) if isinstance(x,dict) and x.get('type') in ('image','mface')]
            quoted=SimpleNamespace(group=e.group,user=str(raw.get('user_id','')),mid=str(mid),at=float(raw.get('time',0)),image_refs=images)
            observe(adapter,quoted)
        except (ValueError,OSError):pass
    # A generic reference to a recent speaker is not a request to look at
    # unrelated older images. Only explicit image references search backwards.
    relevant=bool(re.search(r'图片|照片|表情|截图|截屏|图里|图中|画面|榜|排行|两张|两幅|这.{0,8}图|那.{0,8}图|第[一二三四五六七八九十\d]+张|几张|哪些',e.text))
    # References to saved library items must not pull unrelated recent group
    # images into the request. Current and genuinely quoted images still win.
    library_reference=bool(re.search(r'收藏的|保存的|本地(?:表情|图片|图)|表情库',e.text))
    generic_recent=bool(re.search(r'刚才|上面|前面|上一(?:条|位)',e.text)) and not relevant
    # "What I sent" must resolve to this sender only; another member's recent
    # image is not a substitute, even when it is newer.
    own_reference=bool(re.search(r'我(?:刚才|刚刚|刚|上(?:一条)?|前面)?(?:发|上传|拍|贴|扔)(?:的|那|这)|我的(?:图|图片|照片|表情)',e.text))
    now=adapter.ctrl.clock()
    allowed=getattr(e,'context_message_ids',None)
    with adapter.media.access.connect() as db:
        rows = [dict(r) for r in db.execute('''SELECT s.* FROM controller_image_sources s
                JOIN chat_media_assets a ON a.id=s.asset_id AND a.session_id=s.session_id
                WHERE s.session_id=? AND s.valid=1 AND s.at>=? AND s.at<=?
                ORDER BY s.at DESC,s.position DESC LIMIT 120''', (row['id'],now-MAX_AGE,now))]
    if allowed is not None:rows=[r for r in rows if r['message_id'] in allowed]
    current=[r for r in rows if r['message_id']==e.mid]
    quoted=[r for r in rows if r['message_id'] in refs]
    prior=[r for r in rows if r['message_id']!=e.mid and r['message_id'] not in refs] if relevant and not library_reference else []
    comparison=bool(re.search(r'两张|两幅|对比|比较|分别|区别|差异|几张|那几张|前面|上面|全部|一起',e.text))
    # A native quote or current attachment is an explicit image target. Do not
    # distract the model with another speaker's recent pixels, or silently
    # substitute them when the quoted source could not be resolved.
    if (current or quoted) and not comparison:
        prior=[]
    elif current and comparison:
        prior=prior[:4]
    elif refs and not quoted and not relevant and not comparison:
        prior=[]
    else:
        prior=prior[:6]
    if generic_recent and not current and not refs:
        with adapter.ctrl.mutex:
            history=[x for x in adapter.ctrl.history.get(e.group,()) if x.mid!=e.mid and x.user!=adapter.ctrl.c['bot_qq']]
        latest=history[-1] if history else None
        if latest is not None:
            prior=[r for r in rows if r['message_id']==latest.mid]
    if own_reference:prior=[r for r in prior if r['sender']==e.user]
    # A direct follow-up often arrives as a separate text right after an image.
    # Attach the same sender's latest image within a short window even when the
    # text has no explicit image words; a failed quote still never falls back.
    if not current and not quoted and not prior and not refs and not getattr(e,'topic',False):
        follow=[r for r in rows if r['sender']==e.user and r['at']>=now-300]
        if follow:prior=follow[:3] if relevant else follow[:1]
    if re.search(r'第一张|第一幅',e.text) and len(prior)>=2:prior=prior[1:2]
    elif re.search(r'第二张|第二幅',e.text):prior=prior[:1]
    if getattr(e, 'forward_source_message_ids', None):
        prior = []  # An identified card owns the image reference in this turn.
    selected=(current+quoted+prior)[:MAX_IMAGES]
    selected.sort(key=lambda r:(r['at'],r['position']))
    if adapter.memory is not None:
        with adapter.memory.store.connect() as db:
            selected=[r for r in selected if r['memory_message_id'] is None or db.execute('SELECT 1 FROM messages WHERE id=?',(r['memory_message_id'],)).fetchone()]
    e.image_source_candidates=selected
    e.received_image_aids={r['asset_id'] for r in selected}
    if not hasattr(e, 'image_sources'):
        e.image_sources = []
        e.image_message_versions = []
    selected = [*getattr(e, 'forward_images', ()), *selected][:MAX_IMAGES]
    versions = {}
    if adapter.memory is not None:
        from .tulpa import fingerprint
        target,_=adapter.memory_target(e)
        with adapter.memory.store.connect() as db:
            for source in selected:
                original=db.execute('SELECT * FROM messages WHERE platform=? AND conversation_id=? AND source_id=?',
                    (target['platform'],target['conversation_id'],source['message_id'])).fetchone()
                if original:
                    versions[source['message_id']] = (original['id'], fingerprint(original))
    if not selected:return [],dict(status='no_relevant_or_expired_image',items=[],video=video_status)
    frames=[];items=[]
    video_ids=getattr(e,'video_message_ids',set())
    for source in selected:
        mid = source['message_id']
        forwarded = 'ref' in source
        kind = 'video' if not forwarded and mid in video_ids else 'image'
        item = dict(message_id=mid, kind=kind, position=source['position'])
        if forwarded:
            item.update(origin='forward', forward_image_index=source['position'])
        else:
            item.update(sender=source['sender'], asset_id=source['asset_id'], at=source['at'],
                        origin='current' if mid==e.mid else 'quoted' if mid in refs else 'prior')
        if not vision:
            items.append(dict(item, status='not_read'))
            continue
        try:
            if forwarded:
                result, pictures = _read_forward_image(adapter, grant, row, source['ref'])
            else:
                result,pictures=adapter.read(grant,row,source['asset_id'],'read_chat_image',adapter.ctrl.stopping)
            for picture in pictures:
                frames.append(dict(type='image_url',image_url=dict(url='data:'+picture.mimeType+';base64,'+picture.data)))
            items.append(dict(item,
                status='pixels_provided' if pictures else 'unavailable',tiles=len(pictures),
                ocr_text=str(result.get('ocr_text') or ''),ocr_status=str(result.get('ocr_status') or ''),
                ocr_confidence=result.get('ocr_confidence')))
            if pictures:
                version = versions.get(mid)
                if version is not None and version not in e.image_message_versions:
                    e.image_message_versions.append(version)
                if not forwarded:
                    evidence = (row['id'], source['asset_id'], source['at'])
                    if evidence not in e.image_sources:
                        e.image_sources.append(evidence)
        except (ValueError,OSError) as exc:
            from .media_errors import diagnostic
            items.append(dict(item,status='unavailable',
                              exception_type=type(exc).__name__,diagnostic=diagnostic(exc,'image_read')))
    e.image_pixels_provided=bool(frames)
    if not vision:
        return [], dict(status='vision_not_enabled', items=items, video=video_status,
                        note='当前模型未声明视觉能力，未读取图片或视频像素。不能猜测内容。')
    return frames,dict(status='pixels_provided' if frames else 'unavailable',items=items,video=video_status,
                        limits=dict(images=MAX_IMAGES,videos=1,frames_per_video=2,source_age_seconds=MAX_AGE,
                                    source_bytes=24*1024*1024,tiles_per_image=4,local_ocr=True))
