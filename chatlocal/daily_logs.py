"""Bounded views/exports of the existing message DB and rotating runtime files."""
import base64
from datetime import datetime
import json,math,re,time
from zoneinfo import ZoneInfo
from .runtime_logs import records,summary,clean
from .version import VERSION

STATES={'received','blocked','queued','processing','sent','partial','failed','unknown','cancelled','merged','handled','ignored'}
def filters(body,now=None):
    if not isinstance(body,dict) or set(body)-{'source','sender','state','since','until','cursor','limit'}:raise ValueError('消息筛选字段无效。')
    now=time.time() if now is None else now
    out={k:str(body.get(k,'')).strip() for k in ('source','sender','state','cursor')}
    if out['source'] and not re.fullmatch(r'(group|private):[1-9][0-9]{0,11}',out['source']):raise ValueError('来源须为group:群号或private:管理员QQ。')
    if out['sender'] and not re.fullmatch(r'[1-9][0-9]{0,11}',out['sender']):raise ValueError('发送者QQ无效。')
    if out['state'] and out['state'] not in STATES:raise ValueError('消息结果无效。')
    if len(out['cursor'])>500:raise ValueError('分页位置过长。')
    for key,default in (('since',max(0,now-86400)),('until',now)):
        out[key]=float(body.get(key,default))
        if not math.isfinite(out[key]) or out[key]<0:raise ValueError('时间范围无效。')
    if out['until']<out['since']:raise ValueError('结束时间早于开始时间。')
    out['limit']=int(body.get('limit',50))
    if not 1<=out['limit']<=200:raise ValueError('每页须为1至200条。')
    return out

def page(closure,body,*,account=''):
    query=filters(body,closure.clock())
    scope={'account':account} if account else {}
    rows=closure.records(**dict(query,limit=query['limit']+1),**scope)
    more=len(rows)>query['limit'];rows=rows[:query['limit']]
    cursor=base64.urlsafe_b64encode(json.dumps([rows[-1]['at'],rows[-1]['id']]).encode()).decode().rstrip('=') if rows and more else None
    return dict(items=rows,next_cursor=cursor,has_more=more,filters=query,updated_at=closure.clock())

def scrub(value,secrets=()):
    """Preserve readable selected content; omit credentials and all URL queries."""
    if isinstance(value,dict):return {k:scrub(v,secrets) for k,v in value.items() if k in ('total_tokens','prompt_tokens','completion_tokens','input_tokens','output_tokens','reserved_tokens','unknown_tokens') or not re.search(r'authorization|cookie|password|api.?key|token|secret|credential',k,re.I)}
    if isinstance(value,list):return [scrub(v,secrets) for v in value]
    if not isinstance(value,str):return value
    for key in sorted((str(x) for x in secrets if x and len(str(x))>=4),key=len,reverse=True):value=value.replace(key,'[已脱敏]')
    value=re.sub(r'(?im)(authorization|cookie|set-cookie)\s*:\s*[^\r\n]+',r'\1: [已脱敏]',value)
    value=re.sub(r'(?i)Bearer\s+[^\s,;]+|sk-[A-Za-z0-9_-]+','[已脱敏]',value)
    value=re.sub(r'(https?://)[^/\s@]+@',r'\1[用户信息已移除]@',value)
    value=re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|token|password|secret)\s*[=:]\s*)[^\s,;"}&]+',r'\1[已脱敏]',value)
    return re.sub(r'(https?://[^\s<>"?#]+)[?#][^\s<>"\]]+',r'\1?[参数已移除]',value)

def message_record(row,include_content=False):
    data=row['data'];rolled=data.get('rolled') is True
    source_segments=row.get('linked_segments') or data.get('segments',[])
    segments=[{k:s[k] for k in ('index','kind','state','message_id','permit_id','error_code') if k in s} for s in source_segments if isinstance(s,dict)]
    result={k:row.get(k) for k in ('id','account','source','sender','message_id','at','updated','state','reason')}
    result.update(linked_state=row.get('linked_state'),trigger=data.get('trigger'),dice=dict(rolled=rolled,rng=data.get('rng') if rolled else None,threshold=data.get('threshold') if rolled else None,reason=data.get('decision_reason') or row.get('reason') or '未触发参与骰',allowed=data.get('allowed')),
                  content_expired=bool(data.get('content_expired')),model_called=bool(data.get('model_called')),segments=segments,budget_reservation_id=data.get('budget_reservation_id'),response_record=data.get('response_record'))
    if include_content:
        original=''.join(x.get('data',{}).get('text','') for x in row.get('original',[]) if isinstance(x,dict) and x.get('type')=='text')
        response=str(row.get('linked_response') or data.get('response') or '')
        result.update(original=original[:12000],response=response[:12000],content_truncated=len(original)>12000 or len(response)>12000)
        for target,source in zip(segments,[x for x in source_segments if isinstance(x,dict)]):
            if 'text' in source:target['text']=str(source['text'])[:12000]
    return result

def export_messages(closure,body):
    if set(body)-{'filters','include_content','format'} or type(body.get('include_content',False)) is not bool:raise ValueError('导出选项无效。')
    query=filters(body.get('filters',{}),closure.clock());query['cursor']='';query['limit']=200
    rows=[];truncated=False
    while len(rows)<1001:
        current=page(closure,query);rows.extend(current['items'])
        if not current['has_more']:break
        query['cursor']=current['next_cursor']
    truncated=len(rows)>1000 or current['has_more'];rows=rows[:1000]
    timezone=closure.ledger.policy().get('timezone','Asia/Shanghai');stamp=datetime.fromtimestamp(closure.clock(),ZoneInfo(timezone)).isoformat()
    result=dict(version=VERSION,timezone=timezone,exported_at=stamp,filters={k:v for k,v in query.items() if k not in ('cursor','limit')},include_content=body.get('include_content',False),limit=1000,truncated=truncated,records=[message_record(r,body.get('include_content',False)) for r in rows],note='仅当前筛选，最多1000条；不含记忆库、图片原件、原始配置或凭据。正文过期仍保留UNKNOWN最小审计关联。')
    return scrub(result,getattr(closure,'secrets',()))

def errors(logs,*,since=None,until=None,limit=100):
    now=time.time();since=now-86400 if since is None else float(since);until=now if until is None else float(until)
    if not all(math.isfinite(x) and x>=0 for x in (since,until)) or until<since:raise ValueError('错误时间范围无效。')
    rows,retention=records(logs.directory,since=since,until=until);groups={}
    expected={'paused','central_global_pause','emergency_stop','central_emergency_stop','probability_skip','attention_ignore','attention_observe','observe_no_model','search_not_configured','search_disabled','no_relevant_or_expired_image'}
    permission={'master_left_group','read_only_group','unauthorized_or_wrong_account','private_not_admin','private_scope_denied','permission_revoked','admin_presence_unavailable'}
    qq={'account_mismatch','auth_error','handshake_error','disconnected','login_lost','send_unknown','send_result_unknown','send_failed'}
    for row in rows:
        event=str(row.get('event',''));reason=str(row.get('reason') or row.get('code') or row.get('exception_type') or '')
        if reason in expected:continue
        if not (reason in permission|qq or any(w in event for w in ('failed','failure','error','unavailable')) or any(w in reason for w in ('401','403','429','timeout','denied','budget','unknown','unreadable'))):continue
        kind=('storage' if any(w in event+reason for w in ('database','sqlite','log_unavailable','persistent')) else 'budget' if 'budget' in reason else 'permission' if reason in permission or 'denied' in reason or 'permission' in reason else 'search' if 'search' in event+reason else 'image' if 'image' in event+reason or 'media' in event else 'model' if event.startswith('model') else 'qq' if reason in qq or event in ('receiver','send_failed','driver_error') else 'runtime')
        key=(kind,event,reason,row.get('group',''),row.get('stage',''))
        item=groups.setdefault(key,dict(category=kind,event=event,reason=reason,summary=summary(row),count=0,first_at=row['time'],last_at=row['time'],trace_id=row.get('trace_id',''),record_id=row.get('record_id','')))
        item['count']+=1;item['first_at']=min(item['first_at'],row['time']);item['last_at']=max(item['last_at'],row['time'])
        if row.get('record_id'):item['record_id']=row['record_id']
    items=sorted(groups.values(),key=lambda x:x['last_at'],reverse=True)
    return scrub(dict(version=VERSION,timezone='Asia/Shanghai',filters=dict(since=since,until=until),items=items[:limit],matched=len(items),truncated=retention['truncated'] or len(items)>limit,retention=retention,updated_at=now),logs.secrets)

def encode_export(value,fmt):
    if fmt=='json':return json.dumps(value,ensure_ascii=False,indent=2),'application/json','json'
    if fmt=='jsonl':return '\n'.join(json.dumps(x,ensure_ascii=False) for x in [dict(metadata={k:v for k,v in value.items() if k not in ('records','items')}),*(value.get('records') or value.get('items') or [])])+'\n','application/x-ndjson','jsonl'
    if fmt=='txt':
        head=f"Fabula 本地导出\n版本：{value['version']}\n时区：{value['timezone']}\n筛选：{json.dumps(value.get('filters'),ensure_ascii=False)}\n截断：{'是' if value.get('truncated') else '否'}\n正文：{'已明确包含' if value.get('include_content') else '未包含'}\n\n"
        detail=value.get('records',value.get('items'))
        metadata={k:v for k,v in value.items() if k not in ('records','items','version','timezone','filters','include_content','truncated')}
        return head+json.dumps(metadata,ensure_ascii=False,indent=2)+'\n\n'+('\n\n'.join(json.dumps(x,ensure_ascii=False,indent=2) for x in detail) if detail is not None else ''),'text/plain; charset=utf-8','txt'
    raise ValueError('导出格式须为txt、json或jsonl。')
