"""Daily management over existing controllers, ledgers and local originals."""
import json,sqlite3,time,threading
from pathlib import Path
from urllib.parse import urlparse
from fastapi import HTTPException,Request
from fastapi.responses import Response
from .config import ROOT,DATA,DATA_WARNING
from .version import VERSION
from .daily_logs import page,export_messages,errors,encode_export,scrub

def snapshot(app):
    from .desktop_routes import read_product_settings
    config=read_product_settings(ROOT);controller=app.state.tulpa_controller.status();managed=app.state.tulpa_snowluma.status()
    control=app.state.tulpa_runtime['control'].snapshot();budget=app.state.tulpa_closure.ledger.status();now=time.time()
    receiver=controller.get('receiver') or {};cfg=controller.get('settings') or {};blockers=[]
    def block(code,label):
        if code not in {x['code'] for x in blockers}:blockers.append(dict(code=code,label=label))
    if not config['configured']:block('model_not_configured','模型尚未配置完整')
    if control.get('emergency'):block('emergency','人工急停仍生效')
    for pause in control.get('pauses',[]):
        if pause.get('active',True):block('pause:'+pause['scope_type']+':'+pause.get('scope_id',''),'已暂停：'+str(pause.get('reason') or pause['scope_type']))
    if cfg.get('stopped'):block('manual_stop','用户已停止群聊，需要明确恢复')
    if not cfg.get('enabled'):block('not_enabled','自动回复未启用')
    if cfg.get('mode')!='live':block('observe','当前只观察，不自动回复')
    if not cfg.get('cloud_approved'):block('cloud_not_approved','尚未确认云端模型处理授权')
    if not cfg.get('groups') or not cfg.get('admin_qq'):block('scope_missing','管理账号或获准群未设置')
    if budget.get('remaining_tokens') is not None and budget['remaining_tokens']<=0:block('budget_exhausted','共享额度已用尽或被预留占用')
    if controller.get('block_reason'):block(controller['block_reason'],__import__('chatlocal.runtime_logs',fromlist=['REASONS']).REASONS.get(controller['block_reason'],controller['block_reason']))
    fresh=bool(managed.get('qq_ready') and managed.get('verified_at') and now-managed['verified_at']<=12)
    if not fresh:block('qq_not_ready',str(managed.get('message') or 'QQ尚未真实就绪'))
    if receiver.get('state')!='connected':block('receiver_unavailable','群消息接收链未连接')
    if not controller.get('thread_alive'):block('consumer_unavailable','群聊消费者尚未运行')
    if app.state.tulpa_closure.error:block('log_unavailable','持久日志写入失败，自动请求已停止')
    return dict(version=VERSION,updated_at=now,model=dict(configured=config['configured'],name=config.get('model'),vision=config.get('model_vision')),
        search=dict(configured=bool(config.get('search_base') and config.get('has_search_api_key')),state='configured' if config.get('search_base') and config.get('has_search_api_key') else 'not_configured'),
        component=dict(phase=managed.get('phase'),service_pid=managed.get('service_pid'),qq_ready=fresh,verified_at=managed.get('verified_at'),message=managed.get('message'),conflict=bool(managed.get('conflict'))),
        receiver={k:receiver.get(k) for k in ('state','account','connected_at','last_event_at','last_message_at')},
        consumer=dict(running=controller.get('running'),thread_alive=controller.get('thread_alive')),
        intent=dict(enabled=cfg.get('enabled'),mode=cfg.get('mode'),stopped=cfg.get('stopped',False),reply_groups=cfg.get('reply_groups',[]),admin_qq=cfg.get('admin_qq'),persona_id=cfg.get('persona_id')),
        blockers=blockers,reply_ready=bool(controller.get('reply_ready') and fresh and not blockers),budget=budget,
        local_stickers=dict(directory=str(DATA/'mcp-chat-library'),auto_save=bool(config.get('auto_collect_stickers')),limits=__import__('chatlocal.controller_collection',fromlist=['LIMITS']).LIMITS),
        details=dict(root=str(ROOT),data=str(DATA),data_warning=DATA_WARNING,dsh='disabled',test_monitor='上一轮临时监视器已结束；产品共享预算、暂停及UNKNOWN保护独立有效。'))

def local_stickers(access,*,source='',account='',limit=50,offset=0):
    if not 1<=limit<=100 or not 0<=offset<=10000:raise ValueError('本地表情分页无效。')
    if len(source)>100 or len(account)>30:raise ValueError('筛选过长。')
    where=['local_bytes>0'];args=[]
    if not source and not account:
        from .mcp_sticker_library import SHARED_GRANT_ID,SHARED_ACCOUNT
        where.extend(['grant_id=?','account=?']);args.extend([SHARED_GRANT_ID,SHARED_ACCOUNT])
    if source:where.append('source_cid=?');args.append(source)
    if account:where.append('account=?');args.append(account)
    with access.connect() as db:
        count=db.execute('SELECT count(*) FROM sticker_library WHERE '+' AND '.join(where),args).fetchone()[0]
        rows=db.execute('SELECT * FROM sticker_library WHERE '+' AND '.join(where)+' ORDER BY updated DESC,digest LIMIT ? OFFSET ?',(*args,limit,offset)).fetchall()
    from .mcp_sticker_library import local_original_status
    items=[]
    for row in rows:
        r=dict(row);info=json.loads(r['info']);semantic=json.loads(r['semantic'])
        state=local_original_status(access,r)
        items.append(dict(grant_id=r['grant_id'],account=r['account'],source=r['source_cid'],sha256=r['digest'],
            bytes=r['local_bytes'],format=info.get('format','legacy'),filename=info.get('manual_filename',''),
            description=semantic.get('description',''),understood=bool(r['ready']),availability=state,
            available=state=='local',sendable=state=='local' and bool(r['ready']),
            last_send_state=r['last_state'],updated_at=r['updated']))
    return dict(items=items,matched=count,has_more=offset+len(rows)<count,next_offset=offset+len(rows),
        directory=str(Path(access.path).parent/'mcp-chat-library'),
        note='理解笔记与原件可用性分别显示；原件缺失时保留笔记，不能发送。')

def install(app):
    closure=app.state.tulpa_closure;logs=app.state.tulpa_runtime_logs
    from .auto_sticker_import import AutoStickerImport
    importer=AutoStickerImport(app)
    app.state.tulpa_sticker_importer=importer
    @app.on_event('startup')
    def start_sticker_folder():
        importer.start()
    @app.on_event('shutdown')
    def stop_sticker_folder():
        importer.stop()
    probe_lock=threading.Lock()
    def local(request,write=False):
        if not request.client or request.client.host not in ('127.0.0.1','::1'):raise HTTPException(403)
        origin=str(request.base_url).rstrip('/')
        if urlparse(origin).hostname not in ('127.0.0.1','localhost','::1') or request.headers.get('origin') not in (None,origin) or request.headers.get('sec-fetch-site')=='cross-site':raise HTTPException(403)
        if write and ((request.headers.get('x-tulpa-ui')!='1' and request.headers.get('x-chatweave-ui')!='1') or request.headers.get('content-type','').split(';')[0]!='application/json'):raise HTTPException(403)
    def call(fn):
        try:return fn()
        except ValueError as exc:raise HTTPException(400,str(exc)) from None
        except (OSError,sqlite3.Error):raise HTTPException(503,'本地记录暂不可读；请核对资料位置与权限。') from None
    @app.get('/api/admin/daily/status')
    def status(request:Request):local(request);return call(lambda:snapshot(app))
    @app.get('/api/admin/daily/errors')
    def recent_errors(request:Request,since:float|None=None,until:float|None=None):
        local(request);return call(lambda:errors(logs,since=since,until=until))
    @app.get('/api/admin/daily/message/{rid}')
    def message(request:Request,rid:str):
        local(request)
        import re
        if not re.fullmatch('[a-f0-9]{64}',rid):raise HTTPException(400,'记录编号无效。')
        rows=call(lambda:closure.records(record_id=rid,since=0,limit=1,include_timing=True))
        if not rows:raise HTTPException(404,'该消息已过保存期或不属于当前实例。')
        row=rows[0]
        traces=getattr(app.state,'tulpa_traces',None) or getattr(closure,'thoughts',None)
        if traces is not None:
            linked=traces.get_by_rid(rid)
            if linked:row['thought_trace']=linked
        return row
    @app.get('/api/admin/thoughts')
    def list_thoughts(request:Request,component:str='',group_id:str='',trigger:str='',tool:str='',
                      outcome:str='',has_reply:str='',q:str='',rid:str='',trace_id:str='',
                      since:float=0.0,until:float|None=None,cursor:str='',limit:int=50):
        local(request)
        traces=getattr(app.state,'tulpa_traces',None) or getattr(closure,'thoughts',None)
        if traces is None:
            return dict(items=[],has_more=False,next_cursor=None,updated_at=time.time(),
                        stats=dict(total=0,no_reply_count=0,with_tools=0,reasoning_tokens=0,reasoning_chars=0),
                        facets=dict(components=[],groups=[],tools=[]))
        return call(lambda:traces.list_traces(
            component=component,group_id=group_id,trigger=trigger,tool=tool,
            outcome=outcome,has_reply=has_reply,q=q,rid=rid,trace_id=trace_id,
            limit=limit,cursor=cursor,since=since,until=until,
            sessions_db=DATA/'agent-sessions.sqlite3'))
    @app.post('/api/admin/thoughts/clear')
    def clear_thoughts(request:Request,body:dict|None=None):
        local(request,True)
        payload=body if isinstance(body,dict) else {}
        if set(payload)-{'component'}:raise HTTPException(400,'未知清空参数。')
        traces=getattr(app.state,'tulpa_traces',None) or getattr(closure,'thoughts',None)
        if traces is None:return dict(ok=True,cleared_rows=0,cleared_at=time.time())
        return call(lambda:traces.clear_bodies(component=str(payload.get('component') or '')))
    @app.get('/api/admin/thoughts/{trace_pk}')
    def get_thought(request:Request,trace_pk:str):
        local(request)
        import re
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}',trace_pk):raise HTTPException(400,'思维链记录编号无效。')
        traces=getattr(app.state,'tulpa_traces',None) or getattr(closure,'thoughts',None)
        if traces is None:raise HTTPException(404,'记录不存在或已过保存期。')
        item=call(lambda:traces.get_trace(trace_pk,sessions_db=DATA/'agent-sessions.sqlite3'))
        if item is None:raise HTTPException(404,'记录不存在或已过保存期。')
        return item
    @app.get('/api/admin/daily/stickers')
    def stickers(request:Request,source:str='',account:str='',limit:int=50,offset:int=0):
        local(request);return call(lambda:local_stickers(closure.access,source=source,account=account,limit=limit,offset=offset))
    @app.get('/api/admin/daily/sticker-files')
    def sticker_files(request:Request):
        local(request)
        from .daily_sticker_import import scan
        result=call(lambda:scan(closure.access))
        result['groups']=app.state.tulpa_controller.status()['settings'].get('reply_groups',[])
        result['auto_import']=importer.status()
        return result
    @app.get('/api/admin/daily/sticker-describe')
    def sticker_describe_status(request:Request):
        local(request)
        from .sticker_describe import pending
        return call(lambda:dict(pending=len(pending(closure.access))))
    @app.post('/api/admin/daily/sticker-reconcile')
    def sticker_reconcile(request:Request,body:dict):
        local(request,True)
        if body:raise HTTPException(400,'核对使用当前本地图库，不接受外部路径。')
        library=app.state.tulpa_mcp.tools.chat.media.library
        return call(library.reconcile_local)
    @app.post('/api/admin/daily/sticker-describe')
    def sticker_describe_run(request:Request,body:dict):
        local(request,True)
        from .sticker_describe import run
        limit=(body or {}).get('limit',1) if isinstance(body,dict) else 1
        if type(limit) is not int or not 1<=limit<=3:
            raise HTTPException(400,'每次识图数量须为 1–3。')
        return call(lambda:run(app,limit=limit))
    @app.get('/api/admin/daily/sticker-file')
    def sticker_file(request:Request,name:str):
        local(request)
        from .daily_sticker_import import read_file
        raw,info=call(lambda:read_file(closure.access,name))
        mime={'PNG':'image/png','JPEG':'image/jpeg','GIF':'image/gif','WEBP':'image/webp'}[info['format']]
        return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
    @app.get('/api/admin/daily/sticker-original')
    def sticker_original(request:Request,grant_id:str,account:str,sha256:str):
        local(request)
        import hashlib,re
        from .mcp_sticker_library import SHARED_GRANT_ID,SHARED_ACCOUNT
        shared=(grant_id,account)==(SHARED_GRANT_ID,SHARED_ACCOUNT)
        legacy=bool(re.fullmatch('[a-f0-9]{32}',grant_id) and account.isascii() and account.isdigit())
        if not (shared or legacy) or not re.fullmatch('[a-f0-9]{64}',sha256):raise HTTPException(400,'表情编号无效。')
        with closure.access.connect() as db:
            item=db.execute('SELECT local_bytes,info FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',(grant_id,account,sha256)).fetchone()
        if not item or not item['local_bytes'] or item['local_bytes']>6*1024*1024:raise HTTPException(404,'本地原件不可用。')
        library=app.state.tulpa_mcp.tools.chat.media.library
        path=call(lambda:library.path(grant_id,account,sha256))
        try:raw=path.read_bytes()
        except OSError:raise HTTPException(404,'本地原件不可用。') from None
        if len(raw)!=item['local_bytes'] or hashlib.sha256(raw).hexdigest()!=sha256:raise HTTPException(404,'原件已变化或损坏。')
        fmt=json.loads(item['info']).get('format','')
        mime={'PNG':'image/png','JPEG':'image/jpeg','GIF':'image/gif','WEBP':'image/webp'}.get(fmt)
        if not mime:raise HTTPException(404,'原件格式不可预览。')
        return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
    @app.post('/api/admin/daily/sticker-import')
    def sticker_import(request:Request,body:dict):
        local(request,True)
        if set(body)!={'group','name'}:raise HTTPException(400,'请选择一个文件及当前获准群。')
        from .daily_sticker_import import import_one
        return call(lambda:import_one(app.state.tulpa_controller.controller,body['group'],body['name']))
    @app.post('/api/admin/daily/sticker-import-batch')
    def sticker_import_batch(request:Request,body:dict):
        local(request,True)
        if set(body)!={'group','names'} or not isinstance(body['names'],list) or not 1<=len(body['names'])<=10 or any(not isinstance(n,str) for n in body['names']):
            raise HTTPException(400,'请选择目标群及最多10个文件。')
        from .daily_sticker_import import import_one
        results=[]
        for name in body['names']:
            try:results.append(import_one(app.state.tulpa_controller.controller,body['group'],name))
            except (ValueError,OSError,sqlite3.Error) as exc:results.append(dict(filename=name,state='failed',reason=str(exc) if isinstance(exc,ValueError) else '本地文件或数据库不可用。'))
        return dict(items=results)
    @app.post('/api/admin/daily/export/{kind}')
    def export(kind:str,request:Request,body:dict):
        local(request,True)
        def build():
            from dotenv import dotenv_values
            import re
            current=tuple(v for k,v in dotenv_values(ROOT/'.env').items() if v and re.search('key|token|password|secret|cookie',k,re.I))
            if kind=='messages':value=export_messages(closure,body)
            elif kind=='errors':
                if set(body)-{'filters','format'} or set(body.get('filters',{}))-{'since','until'}:raise ValueError('错误导出选项无效。')
                value=errors(logs,**body.get('filters',{}),limit=1000)
            elif kind=='diagnostics':
                if set(body)-{'format'}:raise ValueError('诊断导出不接受聊天数据。')
                value=scrub(logs.export(app),logs.secrets);value.update(timezone='Asia/Shanghai',filters=dict(instance='current'),truncated=value.get('retention',{}).get('truncated',False))
            else:raise ValueError('导出类别无效。')
            value=scrub(value,current+tuple(logs.secrets))
            text,mime,extension=encode_export(value,body.get('format','json'))
            return Response(text,media_type=mime,headers={'Content-Disposition':f'attachment; filename="Fabula-{kind}.{extension}"','Cache-Control':'no-store'})
        return call(build)
    @app.post('/api/admin/daily/test-qq')
    def test_qq(request:Request,body:dict):
        local(request,True)
        if body:raise HTTPException(400,'QQ检测使用当前已保存设置。')
        if not probe_lock.acquire(blocking=False):raise HTTPException(409,'连接检测正在进行，请等待当前结果。')
        try:
            from .snowluma_setup import test_connection
            from .onebot import configuration
            from .onebot_events import configuration as events_configuration
            http=configuration(ROOT)
            if not http.get('url'):
                result=dict(ok=False,code='not_configured',message='QQ连接尚未配置；请点击“连接并开始群聊”完成账号与群设置。',http_ok=False,receiver=None)
            else:result=test_connection(http,events_configuration(ROOT),service=app.state.tulpa_mcp)
            return scrub(dict(probe=result,status=snapshot(app)),getattr(logs,'secrets',()))
        finally:probe_lock.release()
