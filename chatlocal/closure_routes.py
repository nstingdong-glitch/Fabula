"""Minimal views under the existing runtime management API."""
import sqlite3
from urllib.parse import urlparse
from fastapi import HTTPException,Request

def install(app,closure):
    def allowed_groups():
        controller=getattr(app.state,'tulpa_controller',None)
        if controller is None:return []
        try:
            cfg=controller.configuration()
            return [str(x) for x in (cfg.get('reply_groups') or cfg.get('groups') or [])]
        except (OSError,ValueError):
            return []
    def local(request,write=False):
        if not request.client or request.client.host not in ('127.0.0.1','::1'):raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1','localhost','::1'):raise HTTPException(403)
        if request.headers.get('origin') not in (None,str(request.base_url).rstrip('/')) or request.headers.get('sec-fetch-site')=='cross-site':raise HTTPException(403)
        if write and (request.headers.get('x-tulpa-ui')!='1' or request.headers.get('content-type','').split(';')[0]!='application/json'):raise HTTPException(403)
    def call(fn):
        try:return fn()
        except ValueError as exc:raise HTTPException(400,str(exc)) from None
        except (OSError,sqlite3.Error,RuntimeError):raise HTTPException(503,'持久记录或预算暂不可用；自动请求已拒绝。') from None
    @app.get('/api/admin/runtime/closure')
    def status(request:Request,group:str=''):
        local(request)
        groups=allowed_groups()
        if group and group not in groups:raise HTTPException(400,'只能调整当前允许回复的群。')
        return call(lambda:dict(settings=closure.settings(group or None),
                    global_settings=closure.settings(),group=group,groups=groups,
                    objects=closure.objects(),bot_targets=closure.bot_targets(),
                    budget=closure.ledger.status(),log_error=closure.error))
    @app.put('/api/admin/runtime/closure/settings')
    def settings(request:Request,body:dict):
        local(request,True)
        body=dict(body or {});group=str(body.pop('group_id','') or '')
        if group and group not in allowed_groups():raise HTTPException(400,'只能调整当前允许回复的群。')
        return call(lambda:closure.save_group_settings(group,body) if group else closure.save_settings(body))
    @app.delete('/api/admin/runtime/closure/group/{group}')
    def clear_group(group:str,request:Request):
        local(request,True)
        if group not in allowed_groups():raise HTTPException(400,'只能调整当前允许回复的群。')
        return call(lambda:closure.clear_group_settings(group))
    @app.put('/api/admin/runtime/closure/objects')
    def objects(request:Request,body:dict):
        local(request,True);return call(lambda:closure.save_object(body))
    @app.put('/api/admin/runtime/closure/bots')
    def bots(request:Request,body:dict):
        local(request,True);return call(lambda:closure.save_bot_target(body))
    @app.get('/api/admin/runtime/closure/messages')
    def messages(request:Request,source:str='',sender:str='',state:str='',since:float=0,until:float|None=None,limit:int=100,cursor:str=''):
        local(request)
        from .daily_logs import page
        return call(lambda:page(closure,dict(source=source,sender=sender,state=state,since=since,**({'until':until} if until is not None else {}),limit=limit,cursor=cursor)))
