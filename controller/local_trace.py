"""Ephemeral, bounded local diagnostics. Never records reasoning or environment."""
import collections
import json
import os
import re
import threading


def configure(c):
    d=c.setdefault('diagnostics',{})
    for key,default,maximum in [('max_turns',20,50),('ttl_seconds',7200,86400),('max_bytes',2097152,2097152),('max_turn_bytes',65536,65536)]:
        v=d.setdefault(key,default)
        if not isinstance(v,int) or isinstance(v,bool) or not 1<=v<=maximum: raise ValueError('Invalid diagnostics.'+key)
    return d


class Traces:
    def __init__(self,c,clock):
        self.c,self.clock=c,clock;self.settings=configure(c);self.items=collections.OrderedDict();self.lock=threading.RLock()
        self.secrets=[os.environ.get(c['model']['key_env'],''),os.environ.get(c['onebot']['token_env'],''),os.environ.get(c['listener']['event_token_env'],'')]

    def clean(self,value):
        if isinstance(value,dict):
            return {k:self.clean(v) for k,v in value.items() if not re.search(r'reasoning|thought|authorization|api.?key|access.?token|secret',k,re.I)}
        if isinstance(value,list): return [self.clean(v) for v in value]
        if not isinstance(value,str): return value
        for secret in self.secrets:
            if secret: value=value.replace(secret,'[REDACTED]')
        value=re.sub(r'sk-[A-Za-z0-9_-]+|Bearer\s+\S+','[REDACTED]',value,flags=re.I)
        value=re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|password|密码|密钥)\s*[=:：]\s*)[^\s,;，；"}]+',r'\1[REDACTED]',value)
        value=re.sub(r'(?i)([?&](?:token|key|auth|signature)=)[^&\s]+',r'\1[REDACTED]',value)
        value=re.sub(r'data:image/[^\s]+','[IMAGE OMITTED]',value)
        value=re.sub(r'(?is)<(?:think|thinking|reasoning)>.*?(?:</(?:think|thinking|reasoning)>|$)','[REASONING OMITTED]',value)
        return value

    def prune(self):
        now=self.clock();d=self.settings
        for key in list(self.items):
            if now-self.items[key]['at']>d['ttl_seconds']: del self.items[key]
        while self.items and (len(self.items)>d['max_turns'] or sum(len(json.dumps(v,ensure_ascii=False).encode()) for v in self.items.values())>d['max_bytes']): self.items.popitem(last=False)

    def add(self,key,scope,event,**fields):
        if scope not in self.c['authorized_groups'] and scope!='private:'+self.c['admin']['admin_qq']: return
        with self.lock:
            self.prune()
            row=self.items.setdefault(key,{'id':key,'scope':scope,'at':self.clock(),'events':[]})
            item=self.clean({'event':event,**fields})
            size=len(json.dumps(row,ensure_ascii=False).encode())+len(json.dumps(item,ensure_ascii=False).encode())
            if size<=self.settings['max_turn_bytes']: row['events'].append(item)
            else: row['detail_omitted']='turn_byte_limit'
            self.prune()

    def snapshot(self):
        with self.lock:
            self.prune()
            return {'retention':dict(self.settings),'storage':'process_memory_only','turns':list(self.items.values())}
