"""Local product configuration. Keys are write-only; no secret enters responses."""
import os
import json
import hashlib
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values,set_key
from fastapi import HTTPException,Request
from fastapi.responses import Response
from .config import DATA, ROOT
from . import preferences as ui_prefs

from .version import VERSION
_settings_lock=threading.Lock()
_fields=('API_BASE','API_KEY','MODEL','PROVIDER','API_KEY_HOST','LEARNING_API_BASE','LEARNING_MODEL','LEARNING_API_KEY','SEARCH_BASE','SEARCH_API_KEY','AUTO_COLLECT_STICKERS','MODEL_VISION','MODEL_VISION_MODELS','REPLY_ONEBOT_URL','REPLY_ONEBOT_TOKEN','REPLY_ONEBOT_WS_URL','REPLY_ONEBOT_WS_TOKEN','REPLY_ONEBOT_WS_TOKEN_MODE')
_instances={}
_instances_lock=threading.Lock()

class SettingsConflict(ValueError):
    """The caller edited a different settings revision."""


def _pid_alive(pid):
    """Read-only liveness check; never signals the process."""
    try:
        import ctypes
        handle=ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:return False
        try:
            code=ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):return False
            return code.value==259
        finally:ctypes.windll.kernel32.CloseHandle(handle)
    except (AttributeError,OSError,ValueError):
        return False


def _verify_instance(url,root):
    try:
        raw=str(url or '').strip()
        parsed=urlparse(raw)
        host=(parsed.hostname or '').lower()
        if (parsed.scheme!='http'
                or host not in ('127.0.0.1','localhost','::1')
                or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            return dict(verified=False,version=None)
        _=parsed.port
        import httpx
        with httpx.Client(trust_env=False,timeout=0.8,follow_redirects=False) as client:
            response=client.get(raw.rstrip('/')+'/api/desktop/identity')
        if response.status_code!=200 or len(response.content)>65536:
            return dict(verified=False,version=None)
        data=response.json()
        if not isinstance(data,dict):
            return dict(verified=False,version=None)
        return dict(verified=data.get('product')=='Tulpa' and data.get('storage')==str(root),version=data.get('version'))
    except Exception:
        return dict(verified=False,version=None)


_LOCAL_CLIENT_HOSTS=frozenset(('127.0.0.1','::1','testclient'))
_LOCAL_SERVER_HOSTS=frozenset(('127.0.0.1','localhost','::1','testserver'))


def verify_local_request(request:Request,write:bool=False,*,require_json:bool=True,write_detail:str='请通过本机界面操作。'):
    """Shared loopback, Host, same-origin, Fetch Metadata, and UI-header check."""
    if not request.client or request.client.host not in _LOCAL_CLIENT_HOSTS:
        raise HTTPException(403)
    base=str(request.base_url).rstrip('/')
    base_host=(urlparse(base).hostname or '').lower()
    if base_host not in _LOCAL_SERVER_HOSTS:
        raise HTTPException(403)
    raw_host=request.headers.get('host')
    if raw_host:
        try:
            header_host=(urlparse('http://'+raw_host.strip()).hostname or '').lower()
        except ValueError:
            raise HTTPException(403) from None
        if header_host not in _LOCAL_SERVER_HOSTS:
            raise HTTPException(403)
    origin=request.headers.get('origin')
    sec_fetch_site=(request.headers.get('sec-fetch-site') or '').strip().lower()
    if (origin and origin!=base) or sec_fetch_site=='cross-site':
        raise HTTPException(403,'只允许本机同源操作。')
    if write:
        ui_ok=(request.headers.get('x-chatweave-ui')=='1'
               or request.headers.get('x-tulpa-ui')=='1')
        content_type=request.headers.get('content-type','').split(';')[0].strip().lower()
        if not ui_ok or (require_json and content_type!='application/json'):
            raise HTTPException(403,write_detail)


async def read_json_object(request:Request,*,detail:str='请求体须为合法 JSON 对象。')->dict:
    """Safely parse a JSON request body and ensure it is a JSON object (dict)."""
    try:
        body=await request.json()
    except (ValueError,TypeError):
        raise HTTPException(400,detail) from None
    if not isinstance(body,dict):
        raise HTTPException(400,detail)
    return body


def existing_instance(root):
    """Find another live desktop service for the same data directory."""
    key=str(root)
    now=time.time()
    with _instances_lock:
        cached=_instances.get(key)
        if cached and now-cached[0]<10:return cached[1]
    found=None
    try:
        files=sorted((root/'.tmp').glob('desktop-ready-*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:5]
    except OSError:
        files=[]
    for path in files:
        try:data=json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):continue
        pid,url=data.get('pid'),data.get('url')
        if type(pid) is not int or pid==os.getpid() or not isinstance(url,str) or not _pid_alive(pid):continue
        found=dict(pid=pid,url=url,ready_file=str(path),alive=True,**_verify_instance(url,root))
        break
    with _instances_lock:_instances[key]=(now,found)
    return found


def read_product_settings(root=ROOT):
    values=dotenv_values(root/'.env')
    def value(key):return os.environ.get(key,values.get(key) or '').strip()
    from . import model_provider
    current=dict(API_BASE=value('API_BASE'),MODEL=value('MODEL'),API_KEY=value('API_KEY'),
                 PROVIDER=value('PROVIDER'),API_KEY_HOST=value('API_KEY_HOST'),
                 LEARNING_API_BASE=value('LEARNING_API_BASE'),
                 LEARNING_MODEL=value('LEARNING_MODEL'),
                 LEARNING_API_KEY=value('LEARNING_API_KEY'))
    result = dict(api_base=value('API_BASE'),model=value('MODEL'),has_api_key=bool(value('API_KEY')),
        provider=value('PROVIDER'),
        search_base=value('SEARCH_BASE'), has_search_api_key=bool(value('SEARCH_API_KEY')), auto_collect_stickers=value('AUTO_COLLECT_STICKERS')=='true', collection_limits=dict(per_hour=3,total=100,backoff_seconds=600), model_vision=value('MODEL_VISION')=='true',
        configured=all(value(k) for k in ('API_BASE','API_KEY','MODEL')),
        sender_url=value('REPLY_ONEBOT_URL'),has_sender_token=bool(value('REPLY_ONEBOT_TOKEN')),
        events_url=value('REPLY_ONEBOT_WS_URL'),has_events_token=bool(value('REPLY_ONEBOT_WS_TOKEN')),
        environment_overrides=[k for k in _fields if k in os.environ],
        model_status=model_provider.profile_status(current))
    from .snowluma_managed import connection
    http,ws=connection(root),connection(root,'ws')
    if http is not None:
        result.update(sender_url=http['url'],has_sender_token=bool(http['token']),
                      events_url=ws['url'],has_events_token=bool(ws['token']),managed_onebot=True)
    return result


def settings_revision(root):
    path=root/'.env'
    content=path.read_bytes() if path.exists() else b''
    return hashlib.sha256(content+json.dumps({k:os.environ[k] for k in _fields if k in os.environ},sort_keys=True).encode()).hexdigest()


def save_product_settings(body,root=ROOT,*,replace_onebot_secrets=False,expected_revision=None):
    if not isinstance(body,dict) or set(body)-{'api_base','model','api_key','provider','search_base','search_api_key','auto_collect_stickers','model_vision','sender_url','sender_token','events_url','events_token'}:
        raise ValueError('模型配置字段无效。')
    body=dict(body)
    if 'provider' in body:
        from . import model_provider
        provider=str(body.get('provider') or '').strip()
        preset=next((item for item in model_provider.presets() if item['id']==provider),None)
        if preset is None:
            raise ValueError('未知的模型服务商预设。')
        body['provider']=provider
        if not str(body.get('api_base') or '').strip() and preset.get('base_url'):
            body['api_base']=preset['base_url']
    if set(body)&{'sender_url','sender_token','events_url','events_token'}:
        from .snowluma_managed import manager
        if manager(root).state().get('enabled'):
            raise ValueError('当前正在使用托管 QQ，请先撤销托管授权再配置外部连接。')
    update={}
    if 'provider' in body:
        update['PROVIDER']=body['provider']
    for key,env in [('api_base','API_BASE'),('model','MODEL'),('api_key','API_KEY'),('search_base','SEARCH_BASE'),('search_api_key','SEARCH_API_KEY'),('auto_collect_stickers','AUTO_COLLECT_STICKERS'),('model_vision','MODEL_VISION'),('sender_url','REPLY_ONEBOT_URL'),('sender_token','REPLY_ONEBOT_TOKEN'),('events_url','REPLY_ONEBOT_WS_URL'),('events_token','REPLY_ONEBOT_WS_TOKEN')]:
        if key not in body:continue
        value=body[key]
        if key in ('model_vision','auto_collect_stickers'):
            if type(value) is not bool:raise ValueError('看图与自动收藏选项需要为开或关。')
            update[env]='true' if value else 'false'
            continue
        if not isinstance(value,str) or len(value)>4096 or any(ord(c)<32 for c in value):raise ValueError('配置中不能包含换行或控制字符。')
        value=value.strip()
        if key in ('api_key','search_api_key','sender_token','events_token') and not value and not (replace_onebot_secrets and key!='api_key'):continue
        if key=='events_url' and value:
            from .onebot_events import validate_url
            validate_url(value)
        if key in ('api_base','sender_url','search_base') and value:
            parsed=urlparse(value)
            if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError('请输入完整 HTTP(S) 接口地址，不要在地址中填写密钥。')
            if key=='sender_url' and parsed.hostname not in ('127.0.0.1','localhost','::1'):
                raise ValueError('QQ 发送接口须为本机 localhost 地址。')
            if key=='search_base':
                from .controller_search import validate_base
                validate_base(value)
            value=value.rstrip('/')
        if key in ('api_base','model') and not value:raise ValueError('请填写 API 地址和模型名称。')
        if key=='model' and len(value)>200:raise ValueError('模型名称过长。')
        update[env]=value
    if not update:raise ValueError('没有需要保存的设置。')
    if replace_onebot_secrets:update['REPLY_ONEBOT_WS_TOKEN_MODE']='independent'
    with _settings_lock:
        if expected_revision is not None and settings_revision(root)!=expected_revision:
            raise SettingsConflict('Tulpa 设置已被其他操作修改，未覆盖；请回读当前配置并核对输入。')
        path=root/'.env'
        existing=dotenv_values(path)
        if set(update) & {'API_BASE','API_KEY','MODEL'} and not update.get('API_KEY',os.environ.get('API_KEY',existing.get('API_KEY') or '')):
            raise ValueError('请填写 API Key。')
        # Never send a key saved for one host to a different host. Switching the
        # address/provider requires re-entering the key for that service.
        if update.get('API_KEY'):
            update['API_KEY_HOST']=urlparse(update.get('API_BASE') or existing.get('API_BASE') or '').hostname or ''
        elif update.get('API_BASE'):
            saved_host=str(existing.get('API_KEY_HOST') or '').strip().lower()
            new_host=(urlparse(update['API_BASE']).hostname or '').lower()
            if saved_host and new_host and saved_host!=new_host:
                raise ValueError('当前 API Key 是为 %s 保存的，不能自动发送到 %s；请重新填写新服务的 Key。'%(saved_host,new_host))
        (root/'.tmp').mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='settings-',suffix='.env',dir=root/'.tmp',delete=False) as f:temp=Path(f.name)
        try:
            temp.write_text(path.read_text(encoding='utf-8') if path.exists() else '',encoding='utf-8')
            for key,value in update.items():set_key(str(temp),key,value,quote_mode='always')
            os.replace(temp,path)
            # A deliberate UI save also replaces inherited values in this process
            # so subsequent turns really use the values the user just entered.
            for key,value in update.items():
                if key in os.environ:os.environ[key]=value
        finally:temp.unlink(missing_ok=True)
    if set(body)&{'sender_url','sender_token','events_url','events_token'}:
        manager(root).use_external()
    return read_product_settings(root)


def install_desktop_routes(app,root=ROOT):
    from .snowluma_setup import SetupSessions,SetupError,test_connection,check_account_scope
    snowluma=SetupSessions()
    importing=threading.Lock()
    def local(request,write=False):
        verify_local_request(request,write=write,write_detail='请通过模型设置保存。')

    from .snowluma_managed import manager
    from .snowluma_secure import ManagedError
    managed=manager(root)
    app.state.tulpa_snowluma=managed
    def invalidate_managed():
        from .onebot import invalidate_availability
        invalidate_availability()
        service=getattr(app.state,'tulpa_mcp',None)
        if service:
            service.tools.chat.stop_all(reason='QQ 托管连接或授权已失效')
            with service.tools.qq_lock:service.tools.qq_at=0
    managed.on_invalidated=invalidate_managed
    def check_managed_account(account):
        try:check_account_scope(getattr(app.state,'tulpa_mcp',None),account)
        except SetupError as exc:raise ManagedError(exc.code,str(exc)) from None
    managed.check_account=check_managed_account
    from contextlib import asynccontextmanager
    previous=app.router.lifespan_context
    @asynccontextmanager
    async def managed_lifespan(application):
        async with previous(application) as lifespan_state:
            managed.resume()
            try:yield lifespan_state
            finally:
                import anyio
                await anyio.to_thread.run_sync(managed.close)
    app.router.lifespan_context=managed_lifespan

    def managed_recovery():
        return dict(
            import_existing=dict(method='POST',path='/api/desktop/snowluma/import',fields=['folder'],
                                 note='导入已有 SnowLuma 连接；不重置其管理密码，也不清空 Tulpa 设置。'),
            keep_existing=dict(path='/api/desktop/snowluma/managed',actions=['inspect','select','retry','cancel','revoke'],
                               note='保留现有 QQ 服务；需要换用新服务时请自行退出原服务后重开 QQ。'))

    @app.get('/api/desktop/snowluma/managed')
    def managed_status(request:Request):
        local(request)
        result=managed.status()
        if result.get('code')=='external_hook_present':result['recovery']=managed_recovery()
        return result

    @app.post('/api/desktop/snowluma/managed/{action}')
    def managed_action(action:str,request:Request,body:dict):
        local(request,True)
        try:
            if action=='inspect' and set(body)=={'folder'}:result=managed.inspect(body['folder'])
            elif action=='start':result=managed.begin(body)
            elif action=='select' and set(body)=={'choice_id'}:result=managed.select(body['choice_id'])
            elif action=='retry' and not body:result=managed.retry()
            elif action in ('cancel','revoke') and not body:result=managed.cancel(revoke=action=='revoke')
            else:raise HTTPException(400,'托管操作参数无效。')
            return dict(ok=True,**result)
        except ManagedError as exc:
            payload=dict(ok=False,code=exc.code,message=str(exc),retryable=exc.retryable)
            if exc.code=='external_hook_present':payload['recovery']=managed_recovery()
            return payload

    @app.get('/api/desktop/identity')
    def identity(request:Request):
        local(request)
        return dict(app='ChatWeave',product='Tulpa',version=VERSION,storage=str(root))

    @app.get('/api/desktop/status')
    def status(request:Request):
        local(request)
        from .activity import _guard,_states
        with _guard:busy=any(v['readers'] or v['deleting'] for v in _states.values())
        existing=existing_instance(root)
        try:managed_state=managed.status()
        except Exception:managed_state=dict(phase='error',code='status_failed',message='托管状态读取失败。')
        hook=bool((existing and existing.get('verified')) or managed_state.get('code')=='external_hook_present')
        recovery=dict(
            reuse_existing=dict(available=bool(existing and existing.get('verified')),
                                url=existing.get('url') if existing else None,pid=existing.get('pid') if existing else None,
                                note='检测到同一数据目录的桌面服务；可复用其地址，不要另起第二份服务。'),
            import_existing=dict(method='POST',path='/api/desktop/snowluma/import',fields=['folder'],
                                 note='选择现有 SnowLuma 文件夹导入已有连接；不会清空已保存的 API/OneBot 设置或凭据。'),
            managed=dict(method='GET',path='/api/desktop/snowluma/managed',
                         actions=['inspect','select','retry','cancel','revoke']),
            diagnostics=dict(method='GET',path='/api/desktop/diagnostics'))
        return dict(app='ChatWeave',product='Tulpa',version=VERSION,settings=read_product_settings(root),settings_revision=settings_revision(root),
                    storage=str(root),busy=busy,owned=bool(os.environ.get('CHATWEAVE_SESSION_TOKEN')),
                    external_hook_present=hook,existing_instance=existing,
                    managed=dict(phase=managed_state.get('phase'),enabled=managed_state.get('enabled'),
                                 code=managed_state.get('code'),selection_required=managed_state.get('selection_required')),
                    config=dict(env=str(root/'.env'),preferences=str(DATA/'desktop-preferences.json'),
                                mcp_db=str(DATA/'mcp-access.sqlite3')),
                    recovery=recovery)

    # The desktop service uses a new localhost port on each launch. Persist
    # this display choice beside its data, rather than relying on origin storage.
    preferences=DATA/'ui-preferences.json'
    @app.get('/api/ui-preferences')
    def read_preferences(request:Request):
        local(request)
        # The legacy ``show_reasoning`` key stays; visual fields are additive.
        return ui_prefs.read(root, path=preferences)

    @app.put('/api/ui-preferences')
    def save_preferences(request:Request,body:dict):
        local(request,True)
        # Partial bodies stay valid, so an old front end that only sends
        # ``show_reasoning`` never overwrites theme, character or framing.
        try:
            return ui_prefs.save_theme_character(body,root,path=preferences)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from None

    @app.get('/api/stage/assets')
    def stage_assets(request:Request):
        local(request)
        result=ui_prefs.manifest(root)
        return Response(content=json.dumps(result,ensure_ascii=False),
                        media_type='application/json',headers={'Cache-Control':'no-store'})

    @app.put('/api/desktop/settings')
    def save(request:Request,body:dict):
        local(request,True)
        revision=request.headers.get('if-match')
        if revision is not None:
            revision=revision.strip('"')
            if len(revision)!=64 or any(c not in '0123456789abcdef' for c in revision):
                raise HTTPException(400,'设置修订格式无效。')
        try:
            saved=save_product_settings(body,root,expected_revision=revision)
            from .onebot import invalidate_availability
            invalidate_availability()
            return dict(saved,settings_revision=settings_revision(root))
        except SettingsConflict as exc:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=409,content=dict(detail=str(exc),error_code='revision_conflict',current_revision=settings_revision(root)))
        except ValueError as exc:raise HTTPException(400,str(exc)) from None

    # Independent of model credentials, and shared with the native tray shell.
    desktop_preferences=DATA/'desktop-preferences.json'
    def preferences_value():
        result=dict(mode='',background=False,source='missing')
        try:
            saved=json.loads(desktop_preferences.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return result
        except (OSError,ValueError,AttributeError):
            result['source']='error'
            return result
        if not isinstance(saved,dict):
            result['source']='error'
            return result
        if saved.get('mode') in ('chat','mcp','both'):result['mode']=saved['mode']
        if type(saved.get('background')) is bool:result['background']=saved['background']
        result['source']='file'
        return result

    @app.get('/api/desktop/preferences')
    def desktop_prefs(request:Request):
        local(request)
        return preferences_value()

    @app.put('/api/desktop/preferences')
    def save_desktop_prefs(request:Request,body:dict):
        local(request,True)
        if not body or set(body)-{'mode','background'} or ('mode' in body and body['mode'] not in ('chat','mcp','both')) or ('background' in body and type(body['background']) is not bool):
            raise HTTPException(400,'启动设置无效。')
        with _settings_lock:
            result=preferences_value();result.update(body);result['source']='file'
            desktop_preferences.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix='desktop-prefs-',suffix='.json',dir=desktop_preferences.parent,delete=False) as f:temp=Path(f.name)
            try:
                temp.write_text(json.dumps(result),encoding='utf-8');os.replace(temp,desktop_preferences)
            except OSError:
                raise HTTPException(500,'启动设置写入失败，原设置未被替换。') from None
            finally:temp.unlink(missing_ok=True)
        return result

    @app.post('/api/desktop/model/test')
    def test_model(request:Request,body:dict):
        local(request,True)
        if body:raise HTTPException(400,'检测使用已保存的模型配置。')
        runtime=getattr(app.state,'tulpa_runtime',None)
        if runtime:
            try:runtime['control'].check()
            except ValueError as exc:raise HTTPException(409,str(exc)) from None
        from .config import settings
        from .llm import probe
        return probe(settings())

    def trial_guard(fn):
        """Map the one-shot trial's machine codes without leaking provider text."""
        from fastapi.responses import JSONResponse
        try:
            return fn()
        except ValueError as exc:
            if getattr(exc,'code',None):
                content=dict(detail=str(exc),error_code=exc.code)
                content.update(getattr(exc,'extra',None) or {})
                return JSONResponse(status_code=getattr(exc,'status',400) or 400,content=content,
                                    headers={'Cache-Control':'no-store'})
            raise HTTPException(getattr(exc,'status',400) or 400,str(exc)) from None
        except (sqlite3.Error,OSError):
            return JSONResponse(status_code=503,
                                content=dict(detail='本地账本或活动库暂时无法读写，请稍后重试。',
                                             error_code='budget_unavailable'),
                                headers={'Cache-Control':'no-store'})

    @app.post('/api/desktop/model/trial')
    def start_model_trial(request:Request,body:dict):
        local(request,True)
        from .config import settings
        from .model_trial import begin
        return trial_guard(lambda:begin(root,body,settings(),settings_revision(root)))

    @app.get('/api/desktop/model/trial/{request_id}')
    def model_trial_status(request:Request,request_id:str):
        local(request)
        from .model_trial import status
        return trial_guard(lambda:status(request_id))

    @app.post('/api/desktop/model/trial/{request_id}/cancel')
    def cancel_model_trial(request:Request,request_id:str,body:dict):
        local(request,True)
        if set(body):raise HTTPException(400,'取消试聊不接受请求字段。')
        from .model_trial import cancel
        return trial_guard(lambda:cancel(request_id))

    @app.post('/api/desktop/onebot/test')
    def test_onebot(request:Request,body:dict):
        local(request,True)
        if body:raise HTTPException(400,'检测使用已保存的 OneBot 配置。')
        from .onebot import configuration,invalidate_availability
        from .onebot_events import configuration as events_configuration
        config=configuration(root)
        invalidate_availability()
        if not config['url']:return dict(ok=False,message='尚未配置 OneBot；本地聊天查询仍可使用。')
        service=getattr(app.state,'tulpa_mcp',None)
        if service:
            with service.tools.qq_lock:service.tools.qq_at=0
        return test_connection(config,events_configuration(root),service=service)

    @app.post('/api/desktop/snowluma/inspect')
    def inspect_snowluma(request:Request,body:dict):
        local(request,True)
        if set(body)!={'folder'}:raise HTTPException(400,'请选择 SnowLuma 文件夹。')
        try:return dict(ok=True,**snowluma.inspect(body['folder']))
        except SetupError as exc:return dict(ok=False,code=exc.code,message=str(exc))

    @app.post('/api/desktop/snowluma/import')
    def import_snowluma(request:Request,body:dict):
        local(request,True)
        if not importing.acquire(blocking=False):raise HTTPException(409,'已有连接正在检测，请稍候。')
        try:
            revision=settings_revision(root)
            account,http,ws=snowluma.select(body)
            result=test_connection(http,ws,expected_account=account,service=getattr(app.state,'tulpa_mcp',None))
            if not result['ok']:return dict(result,saved=False,message=result['message']+' 未保存，原连接保持不变。')
            # Configuration may have changed while a network request was pending.
            account2,http2,ws2=snowluma.select(body)
            if (account,http,ws)!=(account2,http2,ws2):raise ValueError('SnowLuma 配置已变化，请重新检测。')
            check_account_scope(getattr(app.state,'tulpa_mcp',None),account)
            settings=save_product_settings(dict(sender_url=http['url'],sender_token=http['token'],events_url=ws['url'],events_token=ws['token']),
                root,replace_onebot_secrets=True,expected_revision=revision)
            from .onebot import invalidate_availability
            invalidate_availability()
            service=getattr(app.state,'tulpa_mcp',None)
            if service:
                with service.tools.qq_lock:service.tools.qq_at=0
            return dict(result,saved=True,settings=settings,message=result['message']+' 已保存到 Tulpa；SnowLuma 配置未改动。')
        except SetupError as exc:return dict(ok=False,saved=False,code=exc.code,message=str(exc))
        except (OSError,ValueError):return dict(ok=False,saved=False,code='save_conflict',message='读取或保存未完成，可能配置已变化或目录不可写。请重新检测；未自动替换其他账号或节点。')
        finally:importing.release()

    @app.get('/api/desktop/diagnostics')
    def diagnostics(request:Request):
        local(request)
        import json
        from desktop.diagnose import collect
        return Response(json.dumps(collect(root),ensure_ascii=False,indent=2),media_type='application/json',
            headers={'Content-Disposition':'attachment; filename="Tulpa-diagnostics.json"','Cache-Control':'no-store'})
